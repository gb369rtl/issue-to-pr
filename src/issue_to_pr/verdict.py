"""The verdict, computed outside the sandbox the agent controlled.

The agent's container can be changed by the agent, so nothing it reports is
trusted. The runner takes the patch out, checks it against the diff rules, and
replays it in a fresh container from the clean image:

1. With only the test part applied, the reproducing test must fail, and for a
   real reason: an assertion or the reported exception, not an import, syntax
   or collection error.
2. With the whole patch applied, the reproducing test must pass.
3. The whole suite must have no failures beyond the baseline taken before the
   agent started. A failure that passes on a re-run is reported as flaky.
4. Every changed Python source file must compile and import with the
   repository's own Python, and the lines the patch added must not use a name
   or a module attribute that does not exist (mcp_servers/import_check.py),
   whether or not a test reaches them. A file that did not import before the
   change is reported and left out.
5. The repository's own checks (checks.py) that passed before the change must
   pass after it.
6. If the patch changes existing test files, the verdict passes but needs a
   person's review: every edited test is named with its changed lines, and the
   files' original versions are run against the patched code, so a test whose
   expectation the patch rewrote shows up as failing (see review.py).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .agent.runner import Submission, Verdict
from .checks import Check, run_check
from .mcp_servers.testrunner import TestRunResult
from .review import TestChange, edited_definitions, existing_test_files, merge
from .flags import risky_lines
from .rules import added_lines, check_patch, is_test_file, parse_patch, split_patch
from .sandbox.docker import DockerSandbox

# A reproducing test that fails with one of these never reached the code under test.
NOT_A_REPRODUCTION = {"ImportError", "ModuleNotFoundError", "SyntaxError", "IndentationError", "TabError"}


@dataclass(frozen=True)
class Baseline:
    failing: frozenset[str]
    passed: int
    collection_errors: tuple[str, ...] = ()

    @classmethod
    def from_run(cls, run: TestRunResult) -> Baseline:
        return cls(
            failing=frozenset(f.nodeid for f in run.failed),
            passed=len(run.passed),
            collection_errors=tuple(e.nodeid for e in run.collection_errors),
        )


@dataclass
class ExternalVerifier:
    """Verifies submissions against `sandbox` (the agent's) using fresh containers."""

    sandbox: DockerSandbox
    baseline: Baseline
    max_changed_lines: int = 300
    # Off only for the gate ablation in the benchmark: the patch then needs no
    # reproducing test, just a source change that keeps the suite green.
    require_reproduction: bool = True
    last_patch: str = ""
    checks: list[dict[str, Any]] = field(default_factory=list)  # one record per submission the verifier judged
    # The repository's own checks, and whether each passed before the agent started.
    repo_checks: list[Check] = field(default_factory=list)
    checks_before: dict[str, bool] = field(default_factory=dict)

    async def __call__(self, submission: Submission, clients: Any = None) -> Verdict:
        return await asyncio.to_thread(self.check, submission)

    def check(self, submission: Submission) -> Verdict:
        patch = self.sandbox.export_patch()
        self.last_patch = patch
        verdict = self._judge(patch, submission.reproducing_test)
        self.checks.append({"attempt": submission.attempt, "passed": verdict.passed, **verdict.details})
        return verdict

    def judge(self, patch: str, repro: str) -> Verdict:
        """The verdict on a change given as a patch against the sandbox's base (`issue-to-pr verify`)."""
        self.last_patch = patch
        return self._judge(patch, repro)

    def _judge(self, patch: str, repro: str) -> Verdict:
        verdict = self._judge_tests(patch, repro)
        # Review flags (flags.py): shown to the reviewer, never a reason to refuse.
        verdict.details["flags"] = risky_lines(patch)
        return verdict

    def _judge_tests(self, patch: str, repro: str) -> Verdict:
        if not patch.strip():
            return Verdict(False, "No change was made.", {"stage": "diff"})
        violations = check_patch(patch, self.max_changed_lines)
        if violations:
            return Verdict(
                False,
                "The diff breaks the runner's rules: " + "; ".join(str(v) for v in violations),
                {"stage": "rules", "violations": [vars(v) for v in violations]},
            )
        tests_part, source_part = split_patch(patch)
        if not tests_part and self.require_reproduction:
            return Verdict(False, "No test was added or changed. Reproduce the issue with a test first.", {"stage": "reproduce"})
        if not source_part:
            return Verdict(False, "Only tests changed: the source still has the bug.", {"stage": "fix"})

        box = self.sandbox.fresh()
        box.start()
        try:
            existing = existing_test_files(patch)
            originals = {path: box.read_text(path) for path in existing}
            sources, old_sources = changed_sources(patch)
            imports_before = box.run_import_check([{"path": p, "added": []} for p in old_sources]) if old_sources else {}
            if box.apply_patch(tests_part).returncode != 0:
                return Verdict(False, "The test changes do not apply to a clean checkout.", {"stage": "apply"})
            before = box.run_tests([repro]) if repro else box.run_tests([])
            if self.require_reproduction:
                problem = _reproduction_problem(before, repro)
                if problem:
                    return Verdict(False, problem, {"stage": "reproduce", "before": _brief(before)})
            if box.apply_patch(source_part).returncode != 0:
                return Verdict(False, "The source changes do not apply to a clean checkout.", {"stage": "apply"})
            after = box.run_tests([repro]) if repro else before
            if repro and repro not in after.passed:
                rerun = box.run_tests([repro])
                flaky = repro in rerun.passed
                return Verdict(
                    False,
                    f"The reproducing test {repro} " + ("passes only on a re-run, so it is flaky." if flaky else "still fails after the fix."),
                    {"stage": "fix", "flaky": flaky, "after": _brief(after)},
                )
            suite = box.run_tests([])
            new_failures = sorted({f.nodeid for f in suite.failed} - self.baseline.failing)
            new_errors = sorted({e.nodeid for e in suite.collection_errors} - set(self.baseline.collection_errors))
            flaky: list[str] = []
            if new_failures:
                rerun = box.run_tests(new_failures)
                flaky = sorted(set(new_failures) & set(rerun.passed))
                new_failures = sorted(set(new_failures) - set(flaky))
            details = {
                "stage": "suite",
                "reproducing_test": repro,
                "before": _brief(before),
                "after": _brief(after),
                "suite_passed": len(suite.passed),
                "suite_failed": len(suite.failed),
                "baseline_failing": sorted(self.baseline.failing),
                "new_failures": new_failures,
                "new_collection_errors": new_errors,
                "flaky": flaky,
            }
            if new_failures or new_errors:
                return Verdict(False, "The fix breaks other tests: " + ", ".join((new_failures + new_errors)[:20]), details)
            if sources:
                lines = added_lines(patch)
                after_imports = box.run_import_check([{"path": p, "added": lines.get(p, [])} for p in sources])
                details["imports"], problems = import_findings(imports_before, after_imports)
                if problems:
                    return Verdict(False, _imports_problem(problems), {**details, "stage": "imports"})
            details["checks"] = self._run_checks(box)
            broken = [c for c in details["checks"] if c["before"] == "passed" and c["after"] == "failed"]
            if broken:
                return Verdict(False, _checks_problem(broken), {**details, "stage": "checks"})
            details["review"] = [item.to_json() for item in self._review(box, existing, originals)]
            return Verdict(True, "", details)
        finally:
            box.stop()

    def _run_checks(self, box: DockerSandbox) -> list[dict[str, Any]]:
        """Run each check that passed before the change; one that already failed is reported and left out."""
        out = []
        for check in self.repo_checks:
            if not self.checks_before.get(check.name):
                out.append({"name": check.name, "command": check.command, "before": "failed", "after": "not run",
                            "exit_code": None, "tail": ""})
                continue
            r = run_check(box, check)
            out.append({"name": check.name, "command": check.command, "before": "passed",
                        "after": "passed" if r["passed"] else "failed", "exit_code": r["exit_code"], "tail": r["tail"]})
        return out

    def _review(self, box: DockerSandbox, existing: list[str], originals: dict[str, str | None]) -> list[TestChange]:
        """Name every edit to an existing test, then run the original test files against the patched code."""
        if not existing:
            return []
        edits: list[TestChange] = []
        for path in existing:
            old, new = originals.get(path), box.read_text(path)
            if old is not None and new is not None:
                edits += edited_definitions(path, old, new)
        box.restore(existing)
        original = box.run_tests(existing)
        failing = sorted({f.nodeid for f in original.failed} - self.baseline.failing)
        if failing:
            rerun = box.run_tests(failing)
            failing = [n for n in failing if n not in set(rerun.passed)]
        messages = {f.nodeid: f.message or f.exception or "" for f in original.failed}
        failures = [{"nodeid": n, "path": n.split("::", 1)[0], "message": messages.get(n, "")} for n in failing]
        uncollectable = {
            e.nodeid.split("::", 1)[0]: e.message or e.exception or "collection error"
            for e in original.collection_errors
            if e.nodeid not in self.baseline.collection_errors
        }
        return merge(edits, failures, uncollectable)


def changed_sources(patch: str) -> tuple[list[str], list[str]]:
    """The Python source files a patch adds or changes (tests aside: collection imports those), and those that existed before."""
    files = [f for f in parse_patch(patch)
             if f.path.endswith(".py") and not f.is_deleted and not is_test_file(f.path)
             and f.path.rsplit("/", 1)[-1] not in ("setup.py", "conftest.py")]
    return [f.path for f in files], [f.path for f in files if not f.is_new]


def import_findings(before: dict[str, Any], after: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """What the import check found that the patch caused, as file:line sentences; and the record for the verdict."""
    if "error" in after:
        # The check itself could not run here (an unusual environment): say so, but do not fail the patch for it.
        return {"error": after["error"], "files": [], "problems": [], "left_out": []}, []
    broken_before = {
        f["path"] for f in before.get("files", []) if any(p["kind"] in ("import", "syntax") for p in f["problems"])
    }
    problems: list[str] = []
    left_out: list[str] = []
    for f in after.get("files", []):
        for p in f["problems"]:
            text = f"{p.get('file') or f['path']}:{p.get('line') or '?'}: {p['message']}"
            if p["kind"] in ("import", "syntax") and f["path"] in broken_before:
                left_out.append(text)
            else:
                problems.append(text)
    record = {
        "python": after.get("python"),
        "files": [{"path": f["path"], "module": f.get("module"), "imported": f.get("imported")} for f in after.get("files", [])],
        "problems": problems,
        "left_out": left_out,
    }
    return record, problems


IMPORTS_RULE = ("Changed code must import, and must not use a name or a module attribute that does not exist, "
                "even where no test reaches it.")


def _imports_problem(problems: list[str]) -> str:
    """The finding first (it is what the revision table and the agent see first), then the rule."""
    head = problems[0] if len(problems) == 1 else f"{len(problems)} problems in changed code:\n" + "\n".join(
        f"- {p}" for p in problems[:20])
    return f"{head}\n{IMPORTS_RULE}"


def _checks_problem(broken: list[dict[str, Any]]) -> str:
    parts = []
    for c in broken:
        tail = "\n".join(c["tail"].splitlines()[-15:])
        parts.append(f"The repository's check `{c['name']}` (`{c['command']}`) passed before the change and fails after it "
                     f"(exit {c['exit_code']}):\n{tail}")
    return "\n\n".join(parts)


def _reproduction_problem(run: TestRunResult, repro: str) -> str | None:
    if run.collection_errors:
        err = run.collection_errors[0]
        return f"The reproducing test could not be collected ({err.exception or 'collection error'}): fix the test itself."
    outcome = run.outcomes.get(repro)
    if outcome is None:
        return f"The reproducing test {repro} was not found. Give its full node id, e.g. tests/test_x.py::test_y."
    if outcome == "passed":
        return f"The reproducing test {repro} already passes on the unfixed code, so it does not show the bug."
    if outcome == "skipped":
        return f"The reproducing test {repro} is skipped, so it shows nothing."
    failure = next(f for f in run.failed if f.nodeid == repro)
    if failure.phase != "call":
        return f"The reproducing test fails in {failure.phase}, not in the test body: {failure.message}"
    if failure.exception in NOT_A_REPRODUCTION:
        return f"The reproducing test fails with {failure.exception}, which never reaches the bug: {failure.message}"
    return None


def _brief(run: TestRunResult) -> dict[str, Any]:
    return {
        "passed": run.passed[:50],
        "failed": [{"nodeid": f.nodeid, "exception": f.exception, "message": (f.message or "")[:300]} for f in run.failed[:20]],
    }
