"""Run the agent over benchmark tasks and write SWE-bench-format predictions.

Each task runs in its own prebuilt image, with the same sandbox, limits and
outside verdict as a real issue. The agent never sees the task's hidden tests;
they are used only when the predictions are graded.
"""

from __future__ import annotations

import asyncio
import shlex
import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..agent.runner import Budget
from ..issue import Issue
from ..llm import LLM
from ..orchestrate import solve_issue
from ..rules import parse_patch
from ..sandbox.docker import DockerSandbox, SandboxError, _docker
from ..store import RunStore
from .tasks import Task

CONDA_PYTHON_PROBE = "source /opt/miniconda3/bin/activate testbed >/dev/null 2>&1; command -v python"


@dataclass
class TaskRecord:
    instance_id: str
    repo: str
    status: str
    verified: bool
    attempts: int
    tool_calls: int
    cost_usd: float | None
    duration_s: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    edited_files: list[str]
    gold_files: list[str]
    patch_lines: int
    reason: str
    model: str
    gate: bool
    run_id: str = ""
    failure_stage: str = ""
    error: str = ""
    finished_at: float = field(default_factory=time.time)
    # Verified, but the patch changes existing tests: the pull request would open held for a person's review.
    needs_review: bool = False
    tests_changed: list[str] = field(default_factory=list)

    @property
    def localized(self) -> bool:
        return bool(set(self.edited_files) & set(self.gold_files))


# Flags that take a separate value, so the value is kept with its flag.
_VALUE_FLAGS = {"-p", "-o", "-c", "--rootdir", "--confcutdir", "--import-mode", "-W"}
# Flags that shape output only; the tests server sets its own.
_DROP_FLAGS = ("-r", "--tb", "--color", "--no-header", "-q", "-v")


def pytest_command_for(task: Task, python: str) -> str:
    """Pytest with the task's own options, run by the environment's interpreter.

    The task's command ends with the test file the hidden tests live in. Those
    paths are dropped: passing them on would tell the agent where the answer is.
    """
    tokens = shlex.split(task.test_cmd or "pytest")
    if "pytest" in tokens:
        tokens = tokens[tokens.index("pytest") + 1 :]
    kept: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _VALUE_FLAGS and i + 1 < len(tokens):
            kept += [tok, tokens[i + 1]]
            i += 2
            continue
        if tok.startswith("-") and not tok.startswith(_DROP_FLAGS) and tok not in ("-p", "no:cacheprovider"):
            kept.append(tok)
        i += 1
    return " ".join([python, "-m", "pytest", *kept])


def find_python(image: str) -> str:
    done = _docker("run", "--rm", "--network", "none", image, "bash", "-lc", CONDA_PYTHON_PROBE, check=False, timeout=300)
    path = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else ""
    return path or "python"


def run_task(
    task: Task,
    llm: LLM,
    store: RunStore,
    *,
    budget: Budget,
    gate: bool = True,
    workdir: str = "/testbed",
    effort: str | None = "high",
    prune: bool = False,
) -> tuple[TaskRecord, str]:
    """Solve one task. Returns its record and the patch (empty when there is none)."""
    started = time.monotonic()
    blank = dict(
        instance_id=task.instance_id, repo=task.repo, verified=False, attempts=0, tool_calls=0, cost_usd=None,
        input_tokens=0, output_tokens=0, cache_read_tokens=0, edited_files=[], gold_files=task.gold_files,
        patch_lines=0, model=llm.spec, gate=gate,
    )
    if not task.image:
        return TaskRecord(status="error", reason="task has no image", duration_s=0.0, **blank), ""
    sandbox = DockerSandbox(repo=Path("."), name=task.instance_id, workdir=workdir, task_image=task.image)
    try:
        if _docker("image", "inspect", task.image, check=False).returncode != 0:
            _docker("pull", task.image, timeout=3600)
        sandbox.test_cmd = pytest_command_for(task, find_python(task.image))
        outcome = asyncio.run(
            solve_issue(
                repo=Path("."),
                issue=Issue(number=0, title=task.title, body=task.problem_statement),
                llm=llm,
                store=store,
                repository=task.repo,
                budget=budget,
                effort=effort,
                sandbox=sandbox,
                require_reproduction=gate,
            )
        )
    except (SandboxError, subprocess.TimeoutExpired) as exc:
        return TaskRecord(status="error", reason=str(exc)[:500], duration_s=round(time.monotonic() - started, 1), error=type(exc).__name__, **blank), ""
    finally:
        if prune:
            sandbox.remove_image()
            _docker("image", "rm", "--force", task.image, check=False)

    r = outcome.result
    files = parse_patch(outcome.patch)
    stage = outcome.checks[-1].get("stage", "") if outcome.checks else ""
    record = TaskRecord(
        instance_id=task.instance_id,
        repo=task.repo,
        status=r.status,
        verified=outcome.ready_for_pr,
        attempts=r.attempts,
        tool_calls=r.tool_calls,
        cost_usd=r.usage.cost_usd,
        duration_s=r.duration_s,
        input_tokens=r.usage.input_tokens,
        output_tokens=r.usage.output_tokens,
        cache_read_tokens=r.usage.cache_read_tokens,
        edited_files=sorted({f.path for f in files}),
        gold_files=task.gold_files,
        patch_lines=sum(len(f.added) + len(f.removed) for f in files),
        reason=r.reason[:500],
        model=llm.spec,
        gate=gate,
        run_id=r.run_id,
        failure_stage="" if outcome.ready_for_pr else stage,
        needs_review=bool(outcome.review),
        tests_changed=[item["test"] for item in outcome.review],
    )
    return record, outcome.patch


def run_bench(
    tasks: list[Task],
    llm_factory: Callable[[], LLM],
    out_dir: Path,
    *,
    budget: Budget = Budget(),
    gate: bool = True,
    workdir: str = "/testbed",
    effort: str | None = "high",
    prune: bool = False,
    log: Callable[[str], None] = print,
) -> Path:
    """Run every task not yet done in `out_dir` (so an interrupted run can resume)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    records_path = out_dir / "records.jsonl"
    preds_path = out_dir / "predictions.jsonl"
    done = set()
    if records_path.exists():
        done = {json.loads(l)["instance_id"] for l in records_path.read_text(encoding="utf-8").splitlines() if l.strip()}
    store = RunStore(out_dir / "runs.sqlite3")
    for i, task in enumerate(tasks, start=1):
        if task.instance_id in done:
            continue
        llm = llm_factory()
        log(f"[{i}/{len(tasks)}] {task.instance_id}")
        record, patch = run_task(task, llm, store, budget=budget, gate=gate, workdir=workdir, effort=effort, prune=prune)
        log(f"    {record.status} verified={record.verified} cost={record.cost_usd} time={record.duration_s}s")
        with records_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(asdict(record)) + "\n")
        # Only verified patches are submitted: a run that would not open a pull
        # request does not get credit on the benchmark either.
        prediction = {"instance_id": task.instance_id, "model_name_or_path": f"issue-to-pr__{llm.spec}", "model_patch": patch if record.verified else ""}
        with preds_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(prediction) + "\n")
    return out_dir
