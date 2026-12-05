"""The verdict as a record a reviewer can re-run: `issue-to-pr verify <pull request URL>`.

Developers trust AI output "only when they can easily verify the output" (Stack Overflow 2026, as
reported); competitors attach screenshots or recordings, not a check anyone can repeat. So every
pull request issue-to-pr opens (and every revision) carries, at the end of its description, a
machine-readable record of its verdict: the base and head commits, the SHA-256 of the exact change
(`git diff --binary --full-index --no-renames base head`), the reproducing test, the test and
install commands, the sandbox's Python, and the results (the reproducing test before and after, the
suite, the repository's own checks, the import check).

`issue-to-pr verify` reads that record, fetches a clean checkout, recomputes the change's hash,
builds a fresh sandbox from the base, takes the baseline there, and runs the same outside verdict
on the change (verdict.py), then compares each result with the record and says, line by line, what
matches and what does not. `issue-to-pr verify --repo PATH --branch B` does the same for any branch,
without a record, so a developer can check their own work the way issue-to-pr checks its own.

The record is a record, not a signature: anyone who can edit the pull request can edit it. What
makes it trustworthy is that verify recomputes it from the commits, so an edited record shows up as
a mismatch.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .checks import Check, read_checks, run_check
from .sandbox.docker import DockerSandbox
from .sandbox.local import LocalSandbox
from .verdict import Baseline, ExternalVerifier

MARK = "<!-- issue-to-pr:verdict -->"
BLOCK = re.compile(re.escape(MARK) + r"\s*```json\n(.*?)\n```", re.DOTALL)
VERSION = 1


def change_diff(repo: Path, base: str, head: str) -> str:
    """The change between two commits, in the one form both the record and verify hash."""
    done = subprocess.run(["git", "-c", "core.quotepath=off", "diff", "--binary", "--full-index", "--no-renames",
                           "--no-color", "--no-ext-diff", base, head], cwd=repo, capture_output=True, timeout=300)
    if done.returncode != 0:
        raise RuntimeError(f"git diff failed: {done.stderr.decode('utf-8', 'replace')[-300:]}")
    return done.stdout.decode("utf-8", "replace")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def results(check: dict[str, Any]) -> dict[str, Any]:
    """The part of a verdict that verify compares: outcomes, not timings or messages."""
    before = check.get("before") or {}
    after = check.get("after") or {}
    repro = check.get("reproducing_test") or ""
    failed_before = [f for f in before.get("failed") or [] if f.get("nodeid") == repro]
    return {
        "passed": bool(check.get("passed")),
        "stage": check.get("stage") or "",
        "reproducing_test_before": ("failed: " + (failed_before[0].get("exception") or "error")) if failed_before
        else ("passed" if repro in (before.get("passed") or []) else "not run"),
        "reproducing_test_after": "passed" if repro in (after.get("passed") or []) else "failed",
        "suite_passed": int(check.get("suite_passed") or 0),
        "new_failures": sorted(check.get("new_failures") or []) + sorted(check.get("new_collection_errors") or []),
        "import_problems": len(((check.get("imports") or {}).get("problems")) or []),
        "checks": {c["name"]: c.get("after") for c in check.get("checks") or []},
        "tests_needing_review": sorted(str(r.get("test") or "") for r in check.get("review") or []),
        "review_flags": sorted(f"{f['path']}:{f['line']} {f['kind']}" for f in check.get("flags") or []),
    }


def record(*, check: dict[str, Any], base: str, head: str, diff: str, test_cmd: str, install_cmd: str, python: str,
           run_id: str, engine: str, model: str) -> dict[str, Any]:
    return {"version": VERSION, "base": base, "head": head, "diff_sha256": sha256(diff),
            "reproducing_test": check.get("reproducing_test") or "", "test_command": test_cmd,
            "install_command": install_cmd, "python": python, "results": results(check), "run_id": run_id,
            "engine": engine, "model": model, "runner": f"issue-to-pr {__version__}",
            "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}


def block(data: dict[str, Any]) -> str:
    """The record as the end of a pull request's description: folded away, readable, and parseable."""
    return "\n".join([
        "<details><summary>Verdict record, re-runnable with <code>issue-to-pr verify</code></summary>", "",
        f"Anyone can repeat this check on a clean checkout: `issue-to-pr verify <this pull request's URL>` rebuilds "
        "the sandbox from the base, recomputes the change's hash and re-runs the reproducing test and the suite.", "",
        MARK, "```json", json.dumps(data, indent=1, sort_keys=True), "```", "", "</details>"])


def parse(body: str) -> dict[str, Any] | None:
    m = BLOCK.search(body or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) and data.get("version") == VERSION else None


def with_record(body: str, data: dict[str, Any]) -> str:
    """A description with its record replaced by `data` (or added at the end)."""
    start = body.find("<details><summary>Verdict record")
    kept = body[:start].rstrip() if start >= 0 else body.rstrip()
    return kept + "\n\n" + block(data)


# ---------------------------------------------------------------- re-running it


@dataclass
class Line:
    what: str
    recorded: str
    now: str

    @property
    def same(self) -> bool:
        return self.recorded == self.now


@dataclass
class Report:
    matches: bool
    passed: bool  # the re-run verdict passed
    lines: list[Line] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    now: dict[str, Any] = field(default_factory=dict)

    def text(self) -> str:
        rows = [f"{'same' if line.same else 'DIFFERENT':<9}  {line.what}: recorded {line.recorded}; now {line.now}"
                for line in self.lines]
        head = ("Verified: the re-run matches the recorded verdict." if self.matches else
                "Not verified: the re-run does not match the recorded verdict." if self.lines else
                ("The change passes the verdict." if self.passed else "The change does not pass the verdict."))
        return "\n".join([head, *rows, *self.notes])

    def to_json(self) -> dict[str, Any]:
        return {"matches": self.matches, "passed": self.passed, "notes": self.notes, "now": self.now,
                "lines": [{"what": x.what, "recorded": x.recorded, "now": x.now, "same": x.same} for x in self.lines]}


def run_verdict(repo: Path, *, base: str, head: str, reproducing_test: str, test_cmd: str, install_cmd: str,
                python: str, sandbox: str = "docker") -> tuple[dict[str, Any], str]:
    """The outside verdict on base..head, computed afresh: a sandbox built from the base, its baseline, the change.
    Returns the verdict's details and the change."""
    diff = change_diff(repo, base, head)
    subprocess.run(["git", "checkout", "--quiet", "--detach", base], cwd=repo, check=True, capture_output=True)
    if sandbox == "local":
        # The local sandbox runs this machine's Python unless the record names a command other than the default.
        own = test_cmd and test_cmd != "python -m pytest"
        box: Any = LocalSandbox(repo=repo, name=repo.name, **({"test_cmd": test_cmd} if own else {}))
    else:
        box = DockerSandbox(repo=repo, name=repo.name, test_cmd=test_cmd or "python -m pytest",
                            install_cmd=install_cmd or "pip install --no-cache-dir -e .",
                            base_image=f"python:{python or '3.14'}-slim-trixie")
    box.build()
    box.start()
    try:
        baseline = Baseline.from_run(box.run_tests([]))
        checks, _ = read_checks(box.read_text("pyproject.toml"))
        before = [run_check(box, c) for c in checks]
    finally:
        box.stop()
    verifier = ExternalVerifier(box, baseline, repo_checks=[Check(r["name"], r["command"]) for r in before],
                                checks_before={r["name"]: r["passed"] for r in before})
    verdict = verifier.judge(diff, reproducing_test)
    if isinstance(box, LocalSandbox):
        box.remove()
    return {"passed": verdict.passed, "problem": verdict.problem, **verdict.details}, diff


def compare(recorded: dict[str, Any], *, head_now: str, diff: str, details: dict[str, Any]) -> Report:
    now = results({**details, "passed": details.get("passed")})
    lines = [
        Line("head commit", recorded.get("head", ""), head_now),
        Line("change (SHA-256 of the diff from the base)", recorded.get("diff_sha256", ""), sha256(diff)),
    ]
    rec = recorded.get("results") or {}
    for key, what in (("passed", "verdict"), ("reproducing_test_before", "reproducing test, without the change"),
                      ("reproducing_test_after", "reproducing test, with the change"),
                      ("suite_passed", "suite, tests passing"), ("new_failures", "suite, new failures"),
                      ("import_problems", "import check, problems"), ("checks", "the repository's own checks"),
                      ("tests_needing_review", "existing tests changed"),
                      ("review_flags", "review flags (commands, eval, pickles, network)")):
        lines.append(Line(what, json.dumps(rec.get(key), sort_keys=True), json.dumps(now.get(key), sort_keys=True)))
    notes = []
    if recorded.get("head") != head_now:
        notes.append("The pull request has commits after the recorded verdict; the re-run is of its head now.")
    return Report(all(line.same for line in lines), bool(details.get("passed")), lines, notes, now)


def verify_record(repo: Path, recorded: dict[str, Any], *, head_now: str, sandbox: str = "docker") -> Report:
    details, diff = run_verdict(repo, base=recorded["base"], head=head_now,
                                reproducing_test=recorded.get("reproducing_test") or "",
                                test_cmd=recorded.get("test_command") or "", install_cmd=recorded.get("install_command") or "",
                                python=recorded.get("python") or "", sandbox=sandbox)
    return compare(recorded, head_now=head_now, diff=diff, details=details)


def verify_branch(repo: Path, *, branch: str, base: str, reproducing_test: str, test_cmd: str = "",
                  install_cmd: str = "", python: str = "", sandbox: str = "docker") -> Report:
    """Any branch against its base, with no record: does the change pass issue-to-pr's verdict?"""
    with tempfile.TemporaryDirectory(prefix="itp-verify-") as tmp:
        clone = Path(tmp) / "repo"
        subprocess.run(["git", "clone", "--quiet", "--no-local", str(repo), str(clone)], check=True, capture_output=True)
        head = _rev(clone, f"origin/{branch}") or _rev(clone, branch)
        base_commit = _rev(clone, f"origin/{base}") or _rev(clone, base)
        if not head:
            raise ValueError(f"the branch {branch!r} is not in the repository at {repo}")
        if not base_commit:
            raise ValueError(f"the base branch {base!r} is not in the repository at {repo}; pass the right base")
        merge_base = subprocess.run(["git", "merge-base", base_commit, head],
                                    cwd=clone, capture_output=True, text=True, check=True).stdout.strip()
        details, diff = run_verdict(clone, base=merge_base, head=head, reproducing_test=reproducing_test,
                                    test_cmd=test_cmd, install_cmd=install_cmd, python=python, sandbox=sandbox)
    now = results(details)
    notes = [f"Base {merge_base[:12]}, head {head[:12]}, change {sha256(diff)[:16]}.",
             *([f"Why it does not pass: {details.get('problem')}"] if not details.get("passed") else [])]
    return Report(False, bool(details.get("passed")), [], notes, {**now, "base": merge_base, "head": head,
                                                                    "diff_sha256": sha256(diff)})


def _rev(repo: Path, ref: str) -> str:
    done = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=repo,
                          capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def verify_pull_request(url: str, *, token: str = "", api_url: str = "https://api.github.com", sandbox: str = "docker",
                        out: TextIO | None = None, transport: Any = None) -> Report:
    """Fetch the pull request's description and a clean checkout of its head, and re-run the recorded verdict."""
    from .github.api import GitHub, new_client

    m = re.match(r"^https://[^/]+/([^/]+)/([^/]+)/pull/(\d+)", url.strip())
    if not m:
        raise ValueError(f"{url!r} is not a pull request's address, such as https://github.com/owner/repo/pull/12")
    owner, name, number = m.group(1), m.group(2), int(m.group(3))
    with new_client(transport, base_url=api_url) as client:
        gh = GitHub(owner, name, token, client)
        pr = gh._call("GET", f"{gh.base}/pulls/{number}")
    recorded = parse(pr.get("body") or "")
    if recorded is None:
        raise ValueError("the pull request's description has no issue-to-pr verdict record to compare with")
    head_now = (pr.get("head") or {}).get("sha") or ""
    clone_url = ((pr.get("head") or {}).get("repo") or {}).get("clone_url") or ""
    ref = (pr.get("head") or {}).get("ref") or ""
    with tempfile.TemporaryDirectory(prefix="itp-verify-") as tmp:
        clone = Path(tmp) / "repo"
        env = None
        if token:
            import base64
            import os

            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            host = re.match(r"^(https://[^/]+)", clone_url)
            env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_TERMINAL_PROMPT": "0",
                   "GIT_CONFIG_KEY_0": f"http.{host.group(1) if host else 'https://github.com'}/.extraheader",
                   "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"}
        subprocess.run(["git", "clone", "--quiet", "--filter=blob:none", clone_url, str(clone)], check=True,
                       capture_output=True, env=env, timeout=600)
        subprocess.run(["git", "fetch", "--quiet", "origin", f"refs/heads/{ref}:refs/remotes/origin/{ref}"],
                       cwd=clone, check=True, capture_output=True, env=env, timeout=600)
        fetched = _rev(clone, f"origin/{ref}")
        if head_now and fetched != head_now:
            head_now = fetched or head_now
        if out is not None:
            print(f"Re-running the verdict of {url}: base {recorded['base'][:12]}, head {head_now[:12]}", file=out)
        return verify_record(clone, recorded, head_now=head_now, sandbox=sandbox)

