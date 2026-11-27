"""The local sandbox: the Docker sandbox's steps, run as plain processes on this machine.

It isolates nothing. The agent's commands run as the user running issue-to-pr,
with this machine's network and files, and can reach that user's processes.
Use it for the bundled demo, or for code and issues you trust.

What it keeps from the Docker path:

- the agent works on a scratch copy of the repository at HEAD (one commit, no
  history), so the repository itself is never changed;
- the MCP servers and the runner's own test runs get only a small set of
  environment variables (no provider keys), as the MCP SDK does for stdio servers;
- the verdict is replayed in a fresh copy, the same way it is replayed in a
  fresh container, so only the exported patch counts.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from mcp.client.stdio import get_default_environment

from ..agent.launch import LocalLauncher
from ..mcp_servers.testrunner import TestRunResult
from .docker import SandboxError, import_report, python_of, snapshot

IMPORT_CHECK = Path(__file__).resolve().parents[1] / "mcp_servers" / "import_check.py"

DEFAULT_TEST_CMD = f'"{sys.executable}" -m pytest'
RUNNER_IDENT = ["-c", "user.name=runner", "-c", "user.email=runner@localhost", "-c", "commit.gpgsign=false"]
EXCLUDES = ["*.egg-info/", "__pycache__/", "*.pyc", ".pytest_cache/", ".eggs/"]


def _git(cwd: Path, *args: str, input: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", *args], cwd=cwd, input=input, capture_output=True, timeout=300)
    if check and done.returncode != 0:
        raise SandboxError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[-1000:]}")
    return done


@dataclass
class LocalSandbox:
    """Same interface as DockerSandbox, so the orchestrator and the outside verifier work with either."""

    repo: Path
    name: str = "repo"
    test_cmd: str = DEFAULT_TEST_CMD
    scratch: Path | None = None
    base_dir: Path | None = None
    base_commit: str | None = None
    workdir: Path | None = None
    reused: bool = False
    kind: ClassVar[str] = "local"

    def build(self, timeout: float = 0) -> str:
        """Copy the files git tracks at HEAD into a pristine base: a fresh repository with one commit."""
        if self.base_dir is not None:
            self.reused = True
            return str(self.base_dir)
        if self.scratch is None:
            self.scratch = Path(tempfile.mkdtemp(prefix="itp-local-"))
        base = self.scratch / "base"
        self.base_commit = snapshot(self.repo, base)
        _git(base, "init", "-q", "-b", "main")
        _git(base, "add", "-A")
        _git(base, *RUNNER_IDENT, "commit", "-q", "-m", "base")
        with (base / ".git" / "info" / "exclude").open("a", encoding="utf-8") as fh:
            fh.write("\n".join(EXCLUDES) + "\n")
        self.base_dir = base
        return str(base)

    def start(self) -> str:
        """A working copy of the base for one agent, or for one replay of the verdict."""
        if self.base_dir is None:
            self.build()
        assert self.scratch is not None and self.base_dir is not None
        self.workdir = self.scratch / f"ws-{uuid.uuid4().hex[:10]}"
        shutil.copytree(self.base_dir, self.workdir, symlinks=True)
        return str(self.workdir)

    def launcher(self) -> LocalLauncher:
        if self.workdir is None:
            raise SandboxError("start the sandbox first")
        return LocalLauncher(root=self.workdir, test_cmd=self.test_cmd)

    def export_patch(self) -> str:
        """The change in the working copy as a patch, new files included."""
        assert self.workdir is not None
        others = _git(self.workdir, "ls-files", "--others", "--exclude-standard", "-z").stdout.split(b"\0")
        paths = [p.decode("utf-8", "replace") for p in others if p]
        if paths:
            _git(self.workdir, "add", "--intent-to-add", "--", *paths)
        done = _git(self.workdir, "-c", "core.quotepath=off", "diff", "--binary", "--no-color", "--no-ext-diff", "HEAD")
        return done.stdout.decode("utf-8", "replace")

    def apply_patch(self, patch: str) -> subprocess.CompletedProcess:
        if not patch.strip():
            return subprocess.CompletedProcess([], 0, "", "")
        assert self.workdir is not None
        return _git(self.workdir, "apply", "--whitespace=nowarn", "-", input=patch.encode("utf-8"), check=False)

    def run_command(self, command: str, timeout: float = 600) -> tuple[int, str, bool]:
        """Run a shell command in the working copy, without the server's secrets (the repository's checks)."""
        assert self.workdir is not None
        try:
            done = subprocess.run(command, shell=True, cwd=self.workdir, capture_output=True, text=True,
                                  timeout=timeout, env=get_default_environment())
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return -1, out, True
        return done.returncode, done.stdout + done.stderr, False

    def run_import_check(self, files: list[dict], timeout: float = 180) -> dict:
        """Compile and import changed files with the tests' Python, without the server's secrets."""
        assert self.workdir is not None
        spec = json.dumps({"root": str(self.workdir), "files": files})
        env = {**get_default_environment(), "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            done = subprocess.run([python_of(self.test_cmd), str(IMPORT_CHECK)], input=spec, capture_output=True,
                                  text=True, timeout=timeout, cwd=self.workdir, env=env)
        except subprocess.TimeoutExpired:
            return {"error": f"the import check did not finish within {timeout:.0f} s"}
        return import_report(done.stdout, done.stderr)

    def read_text(self, path: str) -> str | None:
        """A file in the working copy as text, or None if it is not there or lies outside the copy."""
        assert self.workdir is not None
        root = self.workdir.resolve()
        target = (root / path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="replace")

    def restore(self, paths: list[str]) -> None:
        """Put files back as they are in the base commit."""
        assert self.workdir is not None
        if paths:
            _git(self.workdir, "checkout", "HEAD", "--", *paths)

    def run_tests(self, selection: list[str] | None = None, timeout: float = 1200) -> TestRunResult:
        """Run the suite, or a selection, through the tests server's one-shot mode, without the server's secrets."""
        assert self.workdir is not None
        args = [
            sys.executable, "-m", "issue_to_pr.mcp_servers.testrunner", "--root", str(self.workdir),
            "--test-cmd", self.test_cmd, "--once", "--timeout", str(timeout),
        ]
        for item in selection or []:
            args += ["--select", item]
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout + 60, env=get_default_environment())
        if done.returncode != 0 or not done.stdout.strip():
            raise SandboxError(f"test run failed to report: {done.stderr.strip()[-2000:]}")
        return TestRunResult.model_validate_json(done.stdout.strip().splitlines()[-1])

    def fresh(self) -> LocalSandbox:
        """Another, untouched copy of the same base."""
        return LocalSandbox(
            repo=self.repo, name=self.name, test_cmd=self.test_cmd, scratch=self.scratch,
            base_dir=self.base_dir, base_commit=self.base_commit,
        )

    def stop(self) -> None:
        if self.workdir is not None:
            shutil.rmtree(self.workdir, ignore_errors=True)
            self.workdir = None

    def remove(self) -> None:
        """Delete the base and every copy."""
        self.stop()
        if self.scratch is not None:
            shutil.rmtree(self.scratch, ignore_errors=True)
            self.scratch = None
            self.base_dir = None

    def __enter__(self) -> LocalSandbox:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
