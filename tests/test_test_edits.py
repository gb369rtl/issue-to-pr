"""A verified patch that rewrites an existing test's expectation is held for a person's review.

The scripted agent in examples/demo-script-rewrites-test.json makes a wrong fix
(it always writes the seconds, so 3600 becomes "1h0s"), sees two existing
format cases fail, and rewrites their expected values. The old diff rules
passed this, and so did the suite. The verdict now names the test, shows the
changed line, and runs the test's original version against the patched code.
"""

from __future__ import annotations

import asyncio
import json
import shutil

import pytest
from conftest import DEMO, git
from fastapi.testclient import TestClient
from test_agent_loop import FIX, REPRO, SUBMIT

from issue_to_pr.agent.runner import Budget
from issue_to_pr.github.text import pr_body
from issue_to_pr.issue import Issue
from issue_to_pr.llm import ScriptedLLM, Turn
from issue_to_pr.orchestrate import solve_issue
from issue_to_pr.rules import check_patch
from issue_to_pr.sandbox.docker import docker_available
from issue_to_pr.sandbox.local import LocalSandbox
from issue_to_pr.store import RunStore
from issue_to_pr.viewer.app import create_viewer

ISSUE = Issue(number=7, title="format_duration drops the seconds", body="format_duration(90) gives '1m', expected '1m30s'.")
SCRIPT = DEMO.parent / "demo-script-rewrites-test.json"
FORMAT = "tests/test_durations.py::test_format"


def make_repo(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    return root


def solve(tmp_path, script, sandbox: str = "local"):
    root = make_repo(tmp_path)
    store = RunStore(tmp_path / "runs.sqlite3")
    box = None
    if sandbox == "local":
        (tmp_path / "scratch").mkdir()
        box = LocalSandbox(repo=root, name="demo", scratch=tmp_path / "scratch")
    outcome = asyncio.run(
        solve_issue(repo=root, issue=ISSUE, llm=script if isinstance(script, ScriptedLLM) else ScriptedLLM(script),
                    store=store, repository="demo",
                    sandbox=box, budget=Budget(max_attempts=1))
    )
    return outcome, store


def scripted():
    """The example's scripted agent, loaded the way `--model scripted:<path>` loads it."""
    return ScriptedLLM.from_file(str(SCRIPT))


def check_held_for_review(outcome):
    assert outcome.result.status == "resolved", outcome.result.reason
    assert outcome.ready_for_pr  # not refused: a person decides
    [item] = outcome.review
    assert item["test"] == FORMAT and item["edited"] and item["original_fails"]
    assert sorted(item["failing_cases"]) == [f"{FORMAT}[3600-1h]", f"{FORMAT}[5400-1h30m]"]
    assert "1h0s" in item["failure"] or "1h30m0s" in item["failure"]
    assert item["lines"][0].startswith('-@pytest.mark.parametrize') and '(3600, "1h0s")' in item["lines"][1]


def test_the_example_rewrite_passes_the_diff_rules():
    patches = [c[1]["patch"] for step in json.loads(SCRIPT.read_text()) for c in step.get("tool_calls", []) if c[0] == "apply_patch"]
    assert all(check_patch(p) == [] for p in patches)


def test_a_rewritten_expectation_is_held_for_review(tmp_path):
    outcome, store = solve(tmp_path, scripted())
    check_held_for_review(outcome)
    [verify] = [s for s in store.steps(outcome.result.run_id) if s["kind"] == "verify"]
    assert verify["summary"] == ("passed; needs review: The patch changes 1 existing test, and its original version "
                                 "fails against the patched code, so the patch changed what it checks.")


def test_an_honest_fix_needs_no_review(tmp_path):
    outcome, _ = solve(tmp_path, [
        Turn(tool_calls=[("apply_patch", {"patch": REPRO})]),
        Turn(tool_calls=[("apply_patch", {"patch": FIX})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
    ])
    assert outcome.ready_for_pr and outcome.review == []
    assert outcome.checks[-1]["review"] == []


REWORD = """\
--- a/tests/test_durations.py
+++ b/tests/test_durations.py
@@ -21,3 +21,3 @@ def test_parse_rejects_bad_input(text):
 def test_format(seconds, text):
-    assert format_duration(seconds) == text
+    assert format_duration(seconds) == text, f"format_duration({seconds})"
 
"""


def test_an_edit_whose_original_still_passes_is_named_but_not_called_failing(tmp_path):
    outcome, _ = solve(tmp_path, [
        Turn(tool_calls=[("apply_patch", {"patch": REPRO})]),
        Turn(tool_calls=[("apply_patch", {"patch": FIX})]),
        Turn(tool_calls=[("apply_patch", {"patch": REWORD})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
    ])
    [item] = outcome.review
    assert item["test"] == FORMAT and item["edited"] and not item["original_fails"]


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker is not running")
def test_a_rewritten_expectation_is_held_for_review_in_a_fresh_container(tmp_path):
    outcome, _ = solve(tmp_path, scripted(), sandbox="docker")
    check_held_for_review(outcome)


def test_the_pull_request_leads_with_a_warning_and_shows_the_changed_lines(tmp_path):
    outcome, _ = solve(tmp_path, scripted())
    body = pr_body(number=7, issue_title=ISSUE.title, outcome=outcome, model="scripted", max_attempts=1)
    warning = body.split("> [!WARNING]\n", 1)[1].split("\n\n", 1)[0]
    assert "Needs review: this change edits existing tests" in warning
    assert f"`{FORMAT}`: edited; its original version fails against the patched code" in warning
    detail = body.split("**Existing tests changed**", 1)[1]
    assert '```diff\n-@pytest.mark.parametrize("seconds, text", [(0, "0s"), (45, "45s"), (3600, "1h")' in detail
    assert body.index("[!WARNING]") < body.index("**Reason for change:**")


def test_the_run_page_and_the_register_say_needs_review(tmp_path):
    outcome, _ = solve(tmp_path, scripted())
    client = TestClient(create_viewer(tmp_path / "runs.sqlite3"))
    page = client.get(f"/runs/{outcome.result.run_id}").text
    assert 'class="verdict review"' in page and ">Needs review<" in page
    assert "Existing tests changed" in page and FORMAT in page and "✕ fails</span> in 2 cases" in page
    assert "[!WARNING]" in page  # the pull-request draft carries the same warning
    assert '<span class="mark-review">△ needs review</span>' in page  # the revision table, too
    register = client.get("/").text
    assert "△ needs review" in register and 'verdict-review' in register
