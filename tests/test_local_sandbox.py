"""The local sandbox: the Docker path's steps as plain processes, with the verdict replayed in a fresh copy.

It isolates nothing, but it must still leave the repository alone, keep the
runner's own secrets out of the agent's test runs, and judge only the patch.
"""

from __future__ import annotations

import asyncio
import json
import subprocess

from test_agent_loop import FIX, REPRO, SUBMIT, TEST_ID

from issue_to_pr.agent.runner import Budget
from issue_to_pr.issue import Issue
from issue_to_pr.llm import ScriptedLLM, Turn
from issue_to_pr.orchestrate import solve_issue
from issue_to_pr.sandbox.local import LocalSandbox
from issue_to_pr.store import RunStore

ISSUE = Issue(number=7, title="format_duration drops the seconds", body="format_duration(90) gives '1m', expected '1m30s'.")
GOOD = [
    Turn(tool_calls=[("apply_patch", {"patch": REPRO})]),
    Turn(tool_calls=[("run_tests", {"selection": [TEST_ID]})]),
    Turn(tool_calls=[("apply_patch", {"patch": FIX})]),
    Turn(tool_calls=[("submit", SUBMIT)]),
]


def solve(demo_repo, tmp_path, script, **kw):
    store = RunStore(tmp_path / "runs.sqlite3")
    sandbox = LocalSandbox(repo=demo_repo, name="demo", scratch=tmp_path / "scratch")
    (tmp_path / "scratch").mkdir()
    outcome = asyncio.run(
        solve_issue(repo=demo_repo, issue=ISSUE, llm=ScriptedLLM(script), store=store, repository="demo",
                    sandbox=sandbox, budget=Budget(max_attempts=kw.pop("attempts", 3)), **kw)
    )
    return outcome, store, sandbox


def test_a_verified_fix_leaves_the_repository_untouched(demo_repo, tmp_path):
    before = (demo_repo / "durations" / "__init__.py").read_text()
    outcome, store, _ = solve(demo_repo, tmp_path, GOOD)

    assert outcome.result.status == "resolved", outcome.result.reason
    assert outcome.ready_for_pr
    check = outcome.checks[-1]
    assert check["reproducing_test"] == TEST_ID and check["before"]["failed"][0]["exception"] == "AssertionError"
    # The agent worked on a copy: the repository is as it was, with nothing untracked added.
    assert (demo_repo / "durations" / "__init__.py").read_text() == before
    status = subprocess.run(["git", "status", "--porcelain"], cwd=demo_repo, capture_output=True, text=True).stdout
    assert status == ""
    # The run records its setup, and keeps the exact patch the verdict was computed on.
    run = store.run(outcome.result.run_id)
    setup = [s for s in store.steps(run["id"]) if s["kind"] == "setup"]
    assert [s["name"] for s in setup] == ["issue", "image", "baseline"]
    assert json.loads(setup[0]["arguments"])["sandbox"] == "local"
    assert setup[0]["result"].startswith("Issue #7: format_duration drops the seconds")
    assert setup[2]["summary"] == "15 passed, none already failing"
    stored = json.loads(run["result_json"])
    assert stored["patch"] == outcome.patch and "+    if secs or not parts:" in stored["patch"]
    assert run["base_commit"] == outcome.base_commit != ""


def test_the_verdict_ignores_what_the_agent_did_outside_the_patch(demo_repo, tmp_path):
    """A test that already passes is not a reproduction, whatever the agent's own runs said."""
    passing = REPRO.replace('assert format_duration(90) == "1m30s"', 'assert format_duration(60) == "1m"')
    script = [
        Turn(tool_calls=[("apply_patch", {"patch": passing})]),
        Turn(tool_calls=[("apply_patch", {"patch": FIX})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
    ]
    outcome, _, _ = solve(demo_repo, tmp_path, script, attempts=1)
    assert outcome.result.status == "failed"
    assert not outcome.ready_for_pr
    assert "was not found" in outcome.result.reason or "already passes" in outcome.result.reason


def test_a_stop_request_ends_the_run_before_the_agent(demo_repo, tmp_path):
    outcome, store, _ = solve(demo_repo, tmp_path, GOOD, should_stop=lambda: True)
    assert outcome.result.status == "stopped"
    run = store.run(outcome.result.run_id)
    assert run["status"] == "stopped" and run["finished_at"] is not None
    assert "before the sandbox was built" in run["reason"]


def test_a_stop_request_during_the_loop_keeps_the_work_so_far(demo_repo, tmp_path):
    calls = {"n": 0}

    def stop_after_two_model_calls() -> bool:
        return calls["n"] >= 2

    def script(request):
        calls["n"] += 1
        return Turn(tool_calls=[("list_dir", {})])

    outcome, store, _ = solve(demo_repo, tmp_path, script, should_stop=stop_after_two_model_calls)
    assert outcome.result.status == "stopped"
    assert outcome.result.tool_calls == 2
    assert [s["kind"] for s in store.steps(outcome.result.run_id)].count("tool") == 2


def test_test_runs_do_not_see_the_servers_secrets(demo_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-secret-value")
    probe = """\
--- /dev/null
+++ b/tests/test_probe.py
@@ -0,0 +1,4 @@
+import os
+
+def test_no_key_here():
+    assert "ANTHROPIC_API_KEY" not in os.environ
"""
    box = LocalSandbox(repo=demo_repo, name="demo", scratch=tmp_path)
    box.build()
    box.start()
    try:
        assert box.apply_patch(probe).returncode == 0
        result = box.run_tests(["tests/test_probe.py"])
        assert result.passed == ["tests/test_probe.py::test_no_key_here"], result.output_tail
        fresh = box.fresh()
        fresh.start()
        assert not (fresh.workdir / "tests" / "test_probe.py").exists()
        fresh.stop()
    finally:
        box.remove()
    assert not tmp_path.joinpath("base").exists()
