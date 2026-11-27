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
4. If the patch changes existing test files, the verdict passes but needs a
   person's review: every edited test is named with its changed lines, and the
   files' original versions are run against the patched code, so a test whose
   expectation the patch rewrote shows up as failing (see review.py).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .agent.runner import Submission, Verdict
from .mcp_servers.testrunner import TestRunResult
from .review import TestChange, edited_definitions, existing_test_files, merge
from .rules import check_patch, split_patch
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
    checks: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, submission: Submission, clients: Any = None) -> Verdict:
        return await asyncio.to_thread(self.check, submission)

    def check(self, submission: Submission) -> Verdict:
        patch = self.sandbox.export_patch()
        self.last_patch = patch
        verdict = self._judge(patch, submission.reproducing_test)
        self.checks.append({"attempt": submission.attempt, "passed": verdict.passed, **verdict.details})
        return verdict

    def _judge(self, patch: str, repro: str) -> Verdict:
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
            details["review"] = [item.to_json() for item in self._review(box, existing, originals)]
            return Verdict(True, "", details)
        finally:
            box.stop()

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
