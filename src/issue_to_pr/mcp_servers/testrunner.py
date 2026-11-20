"""The tests MCP server: list the tests and run a selection, with structured results.

    python -m issue_to_pr.mcp_servers.testrunner --root /workspace --test-cmd "python -m pytest"

Results come from a small pytest plugin rather than from parsing console
output, so each test is identified by its exact node id, and a failure records
which phase failed and with which exception. That is what lets the runner tell
an assertion failure from an import error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from .common import run_process, trim

PLUGIN_MODULE = "itp_pytest_report"
MAX_TIMEOUT_S = 1800
MAX_LISTED = 2000

Outcome = Literal["passed", "failed", "error", "skipped"]


class TestFailure(BaseModel):
    __test__ = False  # not a pytest test class

    nodeid: str
    outcome: Literal["failed", "error"]
    phase: str
    exception: str | None
    message: str | None
    tail: str


class TestRunResult(BaseModel):
    __test__ = False  # not a pytest test class

    exit_code: int
    timed_out: bool
    duration_ms: int
    passed: list[str]
    failed: list[TestFailure]
    skipped: list[str]
    collection_errors: list[TestFailure]
    output_tail: str

    @property
    def outcomes(self) -> dict[str, Outcome]:
        result: dict[str, Outcome] = {n: "passed" for n in self.passed}
        result.update({n: "skipped" for n in self.skipped})
        result.update({f.nodeid: f.outcome for f in self.failed})
        return result


class TestList(BaseModel):
    __test__ = False  # not a pytest test class

    tests: list[str]
    count: int
    truncated: bool
    errors: str = ""


# "ValueError: ...", "pkg.mod.CustomError: ...", or pytest's own "Failed: DID NOT RAISE ...".
_EXC = re.compile(r"^((?:\w+\.)*(?:\w*(?:Error|Exception|Exit|Interrupt|Warning)|Failed)):")


def exception_type(crash: str | None) -> str | None:
    """The exception class named in pytest's one-line crash message, if any."""
    if not crash:
        return None
    first = crash.strip().splitlines()[0] if crash.strip() else ""
    if first.startswith("assert ") or first == "assert" or first.startswith("AssertionError"):
        return "AssertionError"
    m = _EXC.match(first)
    return m.group(1).rsplit(".", 1)[-1] if m else None


def parse_report(lines: list[str]) -> tuple[list[str], list[TestFailure], list[str], list[TestFailure]]:
    """Fold per-phase records into one outcome per test."""
    order: list[str] = []
    state: dict[str, dict] = {}
    collection: list[TestFailure] = []
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        rec = json.loads(raw)
        if rec["when"] == "collect":
            collection.append(
                TestFailure(
                    nodeid=rec["nodeid"] or "<collection>",
                    outcome="error",
                    phase="collect",
                    exception=exception_type(rec.get("crash")),
                    message=rec.get("crash"),
                    tail=rec.get("text", ""),
                )
            )
            continue
        node = rec["nodeid"]
        if node not in state:
            order.append(node)
            state[node] = {"outcome": "passed"}
        current = state[node]
        if rec["outcome"] == "failed":
            # A failure in setup or teardown is an error; in the call it is a failure.
            kind = "failed" if rec["when"] == "call" else "error"
            if current["outcome"] not in ("failed", "error"):
                current.update(
                    outcome=kind,
                    phase=rec["when"],
                    crash=rec.get("crash"),
                    text=rec.get("text", ""),
                )
        elif rec["outcome"] == "skipped" and current["outcome"] == "passed":
            current["outcome"] = "skipped"

    passed, skipped, failed = [], [], []
    for node in order:
        s = state[node]
        if s["outcome"] == "passed":
            passed.append(node)
        elif s["outcome"] == "skipped":
            skipped.append(node)
        else:
            failed.append(
                TestFailure(
                    nodeid=node,
                    outcome=s["outcome"],
                    phase=s["phase"],
                    exception=exception_type(s.get("crash")),
                    message=s.get("crash"),
                    tail=s.get("text", ""),
                )
            )
    return passed, failed, skipped, collection


def _plugin_dir() -> str:
    """Copy the plugin into a temp dir under a name the repository cannot clash with."""
    target = Path(tempfile.mkdtemp(prefix="itp-plugin-"))
    shutil.copyfile(Path(__file__).with_name("pytest_report_plugin.py"), target / f"{PLUGIN_MODULE}.py")
    return str(target)


def run_pytest(
    root: Path,
    test_cmd: list[str],
    selection: list[str] | None = None,
    timeout_s: float = 600,
    extra_args: list[str] | None = None,
) -> TestRunResult:
    fd, report_name = tempfile.mkstemp(prefix="itp-report-", suffix=".jsonl")
    os.close(fd)  # the plugin opens it by name; an open handle would lock it on Windows
    report = Path(report_name)
    plugin_dir = _plugin_dir()
    env = dict(os.environ)
    env["ITP_REPORT_PATH"] = str(report)
    env["PYTHONPATH"] = plugin_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    args = [*test_cmd, "-p", PLUGIN_MODULE, "-p", "no:cacheprovider", "-q", *(extra_args or []), *(selection or [])]
    try:
        done = run_process(args, cwd=root, timeout_s=timeout_s, env=env)
        lines = report.read_text(encoding="utf-8").splitlines() if report.exists() else []
    finally:
        report.unlink(missing_ok=True)
        shutil.rmtree(plugin_dir, ignore_errors=True)
    passed, failed, skipped, collection = parse_report(lines)
    return TestRunResult(
        exit_code=done.exit_code,
        timed_out=done.timed_out,
        duration_ms=done.duration_ms,
        passed=passed,
        failed=failed,
        skipped=skipped,
        collection_errors=collection,
        output_tail=trim(done.stdout + done.stderr, head=500, tail=3000),
    )


def list_pytest(root: Path, test_cmd: list[str], path: str = "", timeout_s: float = 300) -> TestList:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    args = [*test_cmd, "--collect-only", "-q", "-p", "no:cacheprovider", *([path] if path else [])]
    done = run_process(args, cwd=root, timeout_s=timeout_s, env=env)
    tests = [ln.strip() for ln in done.stdout.splitlines() if "::" in ln and not ln.startswith(" ")]
    errors = "" if done.exit_code in (0, 5) else trim(done.stdout + done.stderr, head=500, tail=2000)
    return TestList(tests=tests[:MAX_LISTED], count=len(tests), truncated=len(tests) > MAX_LISTED, errors=errors)


def build_server(root: Path, test_cmd: list[str]) -> MCPServer:
    root = root.resolve()
    server = MCPServer(name="tests", instructions="List and run the repository's pytest tests.")
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

    @server.tool(annotations=read_only)
    def list_tests(path: str = "") -> TestList:
        """List test node ids, optionally under one file or directory."""
        return list_pytest(root, test_cmd, path)

    @server.tool(annotations=read_only)
    def run_tests(selection: list[str] | None = None, timeout_s: int = 600) -> TestRunResult:
        """Run tests and return which passed, which failed, and the tail of each failure.

        `selection` is a list of node ids, files or directories, for example
        ["tests/test_parse.py::test_minutes"]. Leave it empty to run the whole suite.
        """
        return run_pytest(root, test_cmd, selection or [], max(1, min(timeout_s, MAX_TIMEOUT_S)))

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--test-cmd", default=f"{shlex.quote(sys.executable)} -m pytest")
    parser.add_argument("--once", action="store_true", help="run once, print the result as JSON, and exit (for the runner)")
    parser.add_argument("--select", action="append", default=[], help="with --once: a test id, file or directory")
    parser.add_argument("--timeout", type=float, default=1200)
    args = parser.parse_args()
    if args.once:
        result = run_pytest(args.root, split_command(args.test_cmd), args.select, args.timeout)
        print(result.model_dump_json())
        return
    build_server(args.root, split_command(args.test_cmd)).run("stdio")


def split_command(command: str) -> list[str]:
    """Split a command line; on Windows, also drop the quotes around each part."""
    if os.name == "posix":
        return shlex.split(command)
    return [part.strip('"') for part in shlex.split(command, posix=False)]


if __name__ == "__main__":
    main()
