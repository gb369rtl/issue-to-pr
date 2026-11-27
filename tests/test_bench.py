"""Stage 6: the benchmark harness. Statistics, sampling and reporting need no Docker; one task run does."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from conftest import DEMO
from test_agent_loop import FIX, REPRO, SUBMIT

from issue_to_pr.agent.runner import Budget
from issue_to_pr.bench.grade import GradeReport
from issue_to_pr.bench.report import summarize
from issue_to_pr.bench.run import TaskRecord, run_bench, pytest_command_for
from issue_to_pr.bench.stats import mcnemar_exact, wilson
from issue_to_pr.bench.tasks import Task, select
from issue_to_pr.llm import ScriptedLLM, Turn
from issue_to_pr.sandbox.docker import docker_available


def test_wilson_interval_matches_known_values():
    low, high = wilson(30, 50)
    assert round(low, 3) == 0.462 and round(high, 3) == 0.724
    assert wilson(0, 30)[1] == pytest.approx(0.1135, abs=1e-3)  # zero of 30 still allows up to ~11%


def test_mcnemar_exact():
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(8, 1) == pytest.approx(0.0391, abs=1e-3)
    assert mcnemar_exact(5, 5) == 1.0


ROW = {
    "instance_id": "acme__widgets-12",
    "repo": "acme/widgets",
    "base_commit": "abc",
    "problem_statement": "Widget breaks on empty input\n\nDetails here.",
    "created_at": "2026-08-03T10:00:00",
    "FAIL_TO_PASS": '["tests/test_w.py::test_empty"]',
    "PASS_TO_PASS": '["tests/test_w.py::test_ok"]',
    "patch": "--- a/widgets/core.py\n+++ b/widgets/core.py\n@@ -1 +1 @@\n-a\n+b\n",
    "install_config": {"test_cmd": "pytest -rA --tb=no"},
    "docker_image": "swerebench/sweb.eval.x86_64.acme_1776_widgets-12",
}


def test_task_from_a_dataset_row():
    task = Task.from_row(ROW, split="2026_08")
    assert task.fail_to_pass == ["tests/test_w.py::test_empty"]
    assert task.gold_files == ["widgets/core.py"]
    assert task.test_cmd == "pytest -rA --tb=no" and task.title == "Widget breaks on empty input"
    assert pytest_command_for(task, "/env/bin/python") == "/env/bin/python -m pytest"
    # The hidden tests' file must not reach the agent through the test command.
    leaky = Task.from_row({**ROW, "install_config": {"test_cmd": "pytest --no-header -rA --tb=line --color=no -p no:cacheprovider -W ignore::DeprecationWarning pkg/tests/test_hidden.py"}})
    assert pytest_command_for(leaky, "/env/bin/python") == "/env/bin/python -m pytest -p no:cacheprovider -W ignore::DeprecationWarning"


def test_selection_is_fixed_spread_out_and_respects_the_cutoff():
    rows = []
    for repo in ("a/one", "b/two", "c/three"):
        for i in range(6):
            rows.append(Task.from_row({**ROW, "instance_id": f"{repo}-{i}", "repo": repo, "created_at": f"2026-0{6 + i % 3}-15"}))
    first = select(rows, 7, created_after="2026-07-01", per_repo=3)
    again = select(rows, 7, created_after="2026-07-01", per_repo=3)
    assert [t.instance_id for t in first] == [t.instance_id for t in again]
    assert len(first) == 7 and all(t.created_at >= "2026-07-01" for t in first)
    assert max(sum(t.repo == r for t in first) for r in ("a/one", "b/two", "c/three")) <= 3


def record(iid: str, *, verified: bool, status: str = "resolved", cost: float = 1.0, edited=("pkg/a.py",)) -> TaskRecord:
    return TaskRecord(
        instance_id=iid, repo="r", status=status, verified=verified, attempts=1, tool_calls=10, cost_usd=cost,
        duration_s=300, input_tokens=1, output_tokens=1, cache_read_tokens=0, edited_files=list(edited),
        gold_files=["pkg/a.py"], patch_lines=4, reason="", model="anthropic:claude-opus-5-5", gate=True,
    )


def test_report_counts_honestly():
    records = [
        record("t1", verified=True),
        record("t2", verified=True),  # the runner believed it, the hidden tests did not
        record("t3", verified=False, status="out_of_budget"),
        record("t4", verified=False, status="failed", edited=("other.py",)),
    ]
    grade = GradeReport(resolved={"t1"}, unresolved={"t2", "t3", "t4"}, errors=set(), empty=set())
    baseline = GradeReport(resolved={"t1", "t3"}, unresolved=set(), errors=set(), empty=set())
    summary = summarize(records, grade, baseline)
    rows = summary.rows
    assert rows["resolved"] == 1 and rows["resolve_rate"] == 0.25
    assert rows["verified_but_wrong"] == 1
    assert rows["cost_per_resolved_usd"] == 4.0 and rows["cost_per_attempted_usd"] == 1.0
    assert summary.reasons["out of budget"] == 1 and summary.reasons["could not locate"] == 1
    assert summary.reasons["passed the runner's check, failed the hidden tests"] == 1
    assert rows["paired"] == {"both": 1, "only_ours": 0, "only_baseline": 1, "neither": 2, "mcnemar_p": 1.0}
    assert "95% CI" in summary.markdown


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker is not running")
def test_a_task_runs_from_a_prebuilt_image_and_yields_a_prediction(tmp_path):
    """A local image shaped like a SWE-bench task image: repo at /testbed, with its own git history."""
    ctx = tmp_path / "ctx"
    shutil.copytree(DEMO, ctx / "testbed", ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    (ctx / "Dockerfile").write_text(
        "FROM python:3.15-slim-trixie\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir pytest\n"
        "COPY testbed /testbed\n"
        "RUN cd /testbed && git init -q && git add -A && git -c user.name=u -c user.email=u@x commit -qm one "
        "&& echo later > LATER && git add -A && git -c user.name=u -c user.email=u@x commit -qm 'future fix'\n",
        encoding="utf-8",
    )
    subprocess.run(["docker", "build", "-q", "-t", "itp-fake-task:1", str(ctx)], check=True, capture_output=True, timeout=1800)
    task = Task.from_row({**ROW, "instance_id": "demo__durations-7", "repo": "demo/durations", "docker_image": "itp-fake-task:1",
                          "problem_statement": "format_duration drops the seconds\n\nformat_duration(90) gives '1m'.",
                          "patch": "+++ b/durations/__init__.py\n", "install_config": {"test_cmd": "pytest"}})
    script = [
        Turn(tool_calls=[("run", {"command": "git log --oneline | wc -l"})]),
        Turn(tool_calls=[("apply_patch", {"patch": REPRO})]),
        Turn(tool_calls=[("apply_patch", {"patch": FIX})]),
        Turn(tool_calls=[("submit", SUBMIT)]),
    ]
    llm = ScriptedLLM(script)
    out = run_bench([task], lambda: llm, tmp_path / "run", budget=Budget(max_attempts=1), log=lambda s: None)

    rec = json.loads((out / "records.jsonl").read_text(encoding="utf-8"))
    pred = json.loads((out / "predictions.jsonl").read_text(encoding="utf-8"))
    assert rec["verified"] is True and rec["edited_files"] == ["durations/__init__.py", "tests/test_issue_seconds.py"]
    assert pred["instance_id"] == "demo__durations-7" and "+    if secs or not parts:" in pred["model_patch"]
    # The agent saw one commit: the task image's later history was dropped.
    history = json.loads(llm.requests[1].messages[-1].results[0].content)
    assert history["stdout"].strip() == "1"


def test_report_splits_verified_patches_by_whether_they_were_held_for_review():
    held = record("t2", verified=True)
    held.needs_review, held.tests_changed = True, ["tests/test_w.py::test_ok"]
    records = [record("t1", verified=True), held, record("t3", verified=True)]
    grade = GradeReport(resolved={"t1"}, unresolved={"t2", "t3"}, errors=set(), empty=set())
    summary = summarize(records, grade)
    rows = summary.rows
    assert rows["verified_held_for_review"] == 1 and rows["held_for_review_but_wrong"] == 1
    assert rows["not_held_but_wrong"] == 1
    assert "| Verified but held for review (existing tests changed) | 1, of which 1 failed the hidden tests |" in summary.markdown
    # Records written before the flag existed still load.
    old = {k: v for k, v in record("t9", verified=True).__dict__.items() if k not in ("needs_review", "tests_changed")}
    assert TaskRecord(**old).needs_review is False
