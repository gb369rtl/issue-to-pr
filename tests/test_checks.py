"""The repository's own checks: read from its pyproject.toml, run before and after, and kept out of the agent's reach."""

from __future__ import annotations

import asyncio
import shutil
import sys

import pytest
from conftest import DEMO, git
from test_agent_loop import FIX, REPRO, SUBMIT

from issue_to_pr.agent.runner import Budget
from issue_to_pr.checks import Check, read_checks, run_check
from issue_to_pr.issue import Issue
from issue_to_pr.llm import ScriptedLLM, Turn
from issue_to_pr.orchestrate import solve_issue
from issue_to_pr.rules import check_patch
from issue_to_pr.sandbox.docker import docker_available
from issue_to_pr.sandbox.local import LocalSandbox
from issue_to_pr.store import RunStore

ISSUE = Issue(number=7, title="format_duration drops the seconds", body="format_duration(90) gives '1m', expected '1m30s'.")


def test_checks_are_read_from_the_repositorys_table():
    text = '[project]\nname = "x"\n\n[tool.issue-to-pr.checks]\nlint = "ruff check ."\ntypes = "mypy src"\n'
    assert read_checks(text) == ([Check("lint", "ruff check ."), Check("types", "mypy src")], "")
    assert read_checks('[project]\nname = "x"\n') == ([], "")
    assert read_checks(None) == ([], "")
    checks, problem = read_checks('[tool.issue-to-pr.checks]\nlint = ""\n"bad name!" = "x"\nok = "true"\n')
    assert checks == [Check("ok", "true")] and "lint" in problem and "'bad name!'" in problem
    assert "must map a name to a command" in read_checks('[tool.issue-to-pr]\nchecks = ["ruff"]\n')[1]


def test_the_checks_and_their_tools_configuration_may_not_change():
    def toml_patch(section: str, old: str, new: str, path: str = "pyproject.toml") -> str:
        return f"--- a/{path}\n+++ b/{path}\n@@ -10,2 +10,2 @@ {section}\n-{old}\n+{new}\n"

    assert {v.rule for v in check_patch(toml_patch("[tool.issue-to-pr.checks]", 'lint = "ruff check ."', 'lint = "true"'))} == {"check-config"}
    assert {v.rule for v in check_patch(toml_patch("[tool.ruff.lint]", 'select = ["E"]', "select = []"))} == {"check-config"}
    assert {v.rule for v in check_patch(toml_patch("[mypy]", "strict = True", "strict = False", "setup.cfg"))} == {"check-config"}
    ruff = "--- a/ruff.toml\n+++ b/ruff.toml\n@@ -1 +1 @@\n-line-length = 88\n+line-length = 200\n"
    assert {v.rule for v in check_patch(ruff)} == {"check-config"}


class FakeBox:
    def __init__(self, code=0, out="", timed_out=False):
        self.result = (code, out, timed_out)

    def run_command(self, command, timeout=600):
        return self.result


def test_a_check_result_says_whether_it_passed_with_the_tail_of_its_output():
    assert run_check(FakeBox(0, "All checks passed!\n"), Check("lint", "ruff check ."))["passed"] is True
    failed = run_check(FakeBox(1, "x" * 5000 + "E501 line too long"), Check("lint", "ruff check ."))
    assert failed["passed"] is False and failed["exit_code"] == 1 and failed["tail"].endswith("E501 line too long")
    assert len(failed["tail"]) == 2000
    slow = run_check(FakeBox(124, "", True), Check("types", "mypy ."), timeout=5)
    assert slow["passed"] is False and slow["tail"] == "[stopped after 5 s]"


# A stand-in for a linter, so the test needs nothing installed: no line in the package over 100 characters.
STYLE = """\
import pathlib
import sys

bad = [f"{p}:{i}: line longer than 100 characters"
       for p in sorted(pathlib.Path("durations").rglob("*.py"))
       for i, line in enumerate(p.read_text().splitlines(), 1) if len(line) > 100]
print("\\n".join(bad))
sys.exit(1 if bad else 0)
"""
LONG_LINE_FIX = FIX.replace(
    "+    if secs or not parts:",
    "+    if secs or not parts:  # keep the seconds whenever there are any, as the issue asks, even after minutes and hours",
)


def make_repo(tmp_path, python: str, extra_check: str = ""):
    root = tmp_path / "repo"
    shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    (root / "tools").mkdir()
    (root / "tools" / "style.py").write_text(STYLE, encoding="utf-8")
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    pyproject += f'\n[tool.issue-to-pr.checks]\nstyle = "{python} tools/style.py"\n{extra_check}'
    (root / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    return root


def solve(tmp_path, fix, sandbox="local", extra_check=""):
    python = sys.executable if sandbox == "local" else "python"
    root = make_repo(tmp_path, python, extra_check)
    box = None
    if sandbox == "local":
        (tmp_path / "scratch").mkdir()
        box = LocalSandbox(repo=root, name="demo", scratch=tmp_path / "scratch")
    script = [Turn(tool_calls=[("apply_patch", {"patch": REPRO})]), Turn(tool_calls=[("apply_patch", {"patch": fix})]),
              Turn(tool_calls=[("submit", SUBMIT)])]
    store = RunStore(tmp_path / "runs.sqlite3")
    outcome = asyncio.run(solve_issue(repo=root, issue=ISSUE, llm=ScriptedLLM(script), store=store, repository="demo",
                                      sandbox=box, budget=Budget(max_attempts=1)))
    return outcome, store


def test_a_fix_that_fails_the_repositorys_own_check_is_not_verified(tmp_path):
    outcome, store = solve(tmp_path, LONG_LINE_FIX)
    assert outcome.result.status == "failed" and not outcome.ready_for_pr
    assert "`style`" in outcome.result.reason and "passed before the change and fails after it" in outcome.result.reason
    assert "durations/__init__.py:37: line longer than 100 characters" in outcome.result.reason
    [setup] = [s for s in store.steps(outcome.result.run_id) if s["name"] == "checks"]
    assert setup["summary"] == "style passed"


def test_a_clean_fix_passes_and_a_check_that_already_failed_is_left_out(tmp_path):
    outcome, store = solve(tmp_path, FIX, extra_check='types = "exit 3"\n')
    assert outcome.ready_for_pr, outcome.result.reason
    checks = {c["name"]: c for c in outcome.checks[-1]["checks"]}
    assert checks["style"]["before"] == "passed" and checks["style"]["after"] == "passed"
    assert checks["types"]["before"] == "failed" and checks["types"]["after"] == "not run"
    [setup] = [s for s in store.steps(outcome.result.run_id) if s["name"] == "checks"]
    assert setup["summary"] == "style passed; types already fails, left out of the verdict"


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker is not running")
def test_the_repositorys_own_check_runs_in_the_fresh_container(tmp_path):
    outcome, _ = solve(tmp_path, LONG_LINE_FIX, sandbox="docker")
    assert outcome.result.status == "failed" and "`style`" in outcome.result.reason


def test_the_certificate_and_the_pull_request_name_the_checks(tmp_path):
    from fastapi.testclient import TestClient

    from issue_to_pr.github.text import pr_body
    from issue_to_pr.viewer.app import create_viewer

    outcome, _ = solve(tmp_path, FIX, extra_check='types = "exit 3"\n')
    body = pr_body(number=7, issue_title=ISSUE.title, outcome=outcome, model="scripted", max_attempts=1)
    assert "the repository's own checks pass: `style` (`types` already failed before this change, so not run)" in body
    page = TestClient(create_viewer(tmp_path / "runs.sqlite3")).get(f"/runs/{outcome.result.run_id}").text
    assert 'Check <span class="mono">style</span>' in page and "already, so left out" in page


def test_a_failed_check_reads_as_a_few_words_in_the_register():
    from issue_to_pr.viewer.sheet import short_problem

    assert short_problem("The repository's check `style` (`x`) passed before the change and fails after it") == "a repository check fails"
