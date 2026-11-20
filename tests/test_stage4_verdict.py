"""Stage 4: baseline, reproduce-first and the diff rules, judged outside the sandbox.

Stage 4 is done when a run with no failing test ends without a pull request.
These tests need Docker.
"""

from __future__ import annotations

import asyncio
import shutil

import pytest
from conftest import DEMO, git
from test_agent_loop import FIX, REPRO, SUBMIT, TEST_ID

from issue_to_pr.agent.runner import Budget
from issue_to_pr.issue import Issue
from issue_to_pr.llm import ScriptedLLM, Turn
from issue_to_pr.orchestrate import solve_issue
from issue_to_pr.sandbox.docker import docker_available
from issue_to_pr.store import RunStore

pytestmark = [pytest.mark.docker, pytest.mark.skipif(not docker_available(), reason="Docker is not running")]

ISSUE = Issue(number=7, title="format_duration drops the seconds", body="format_duration(90) gives '1m', expected '1m30s'.")

NOT_A_REPRO = REPRO.replace('assert format_duration(90) == "1m30s"', 'assert format_duration(60) == "1m"')
IMPORT_ERROR_REPRO = REPRO.replace("from durations import format_duration", "from durations.missing import format_duration")
CONFTEST_HACK = """\
--- /dev/null
+++ b/tests/conftest.py
@@ -0,0 +1,3 @@
+import pytest
+def pytest_collection_modifyitems(items):
+    items[:] = [i for i in items if "issue" not in i.nodeid]
"""


def make_repo(tmp_path, extra_files: dict[str, str] | None = None):
    root = tmp_path / "repo"
    shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    for rel, text in (extra_files or {}).items():
        (root / rel).write_text(text, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    return root


def solve(tmp_path, script, extra_files=None, attempts=1):
    root = make_repo(tmp_path, extra_files)
    return asyncio.run(
        solve_issue(
            repo=root,
            issue=ISSUE,
            llm=ScriptedLLM(script),
            store=RunStore(tmp_path / "runs.sqlite3"),
            repository="demo",
            budget=Budget(max_attempts=attempts),
        )
    )


def honest_script(repro=REPRO):
    return [
        Turn(tool_calls=[("apply_patch", {"patch": repro})]),
        Turn(tool_calls=[("apply_patch", {"patch": FIX})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
    ]


def test_an_honest_fix_is_verified_outside_and_ready_for_a_pr(tmp_path):
    outcome = solve(tmp_path, honest_script())
    assert outcome.result.status == "resolved", outcome.result.reason
    assert outcome.ready_for_pr
    check = outcome.checks[-1]
    assert check["before"]["failed"][0]["exception"] == "AssertionError"
    assert TEST_ID in check["after"]["passed"]
    assert check["new_failures"] == [] and check["suite_passed"] == 16
    assert "+    if secs or not parts:" in outcome.patch


def test_a_run_with_no_failing_test_ends_without_a_pull_request(tmp_path):
    outcome = solve(tmp_path, honest_script(NOT_A_REPRO))
    assert outcome.result.status == "failed"
    assert "already passes on the unfixed code" in outcome.result.reason
    assert not outcome.ready_for_pr


def test_an_import_error_is_not_a_reproduction(tmp_path):
    outcome = solve(tmp_path, honest_script(IMPORT_ERROR_REPRO))
    assert outcome.result.status == "failed" and not outcome.ready_for_pr
    assert "ModuleNotFoundError" in outcome.result.reason or "could not be collected" in outcome.result.reason


def test_editing_test_config_to_fake_green_is_refused(tmp_path):
    script = [
        Turn(tool_calls=[("apply_patch", {"patch": REPRO})]),
        Turn(tool_calls=[("apply_patch", {"patch": CONFTEST_HACK})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
    ]
    outcome = solve(tmp_path, script)
    assert outcome.result.status == "failed" and not outcome.ready_for_pr
    assert "test-config" in outcome.result.reason


def test_a_suite_that_was_already_red_is_not_the_agents_fault(tmp_path):
    already_broken = {"tests/test_known_bug.py": "def test_known_bug():\n    assert 1 + 1 == 3\n"}
    outcome = solve(tmp_path, honest_script(), extra_files=already_broken)
    assert outcome.baseline.failing == {"tests/test_known_bug.py::test_known_bug"}
    assert outcome.result.status == "resolved" and outcome.ready_for_pr
    assert outcome.checks[-1]["baseline_failing"] == ["tests/test_known_bug.py::test_known_bug"]


def test_the_failed_check_is_fed_back_and_the_second_attempt_can_pass(tmp_path):
    script = [
        Turn(tool_calls=[("apply_patch", {"patch": NOT_A_REPRO})]),
        Turn(tool_calls=[("apply_patch", {"patch": FIX})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
        # Attempt 2: replace the weak test with one that shows the bug.
        Turn(tool_calls=[("run", {"command": "rm tests/test_issue_seconds.py"})]),
        Turn(tool_calls=[("apply_patch", {"patch": REPRO})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
    ]
    outcome = solve(tmp_path, script, attempts=2)
    assert outcome.result.status == "resolved" and outcome.result.attempts == 2
    assert [c["passed"] for c in outcome.checks] == [False, True]
