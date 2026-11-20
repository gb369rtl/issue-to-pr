"""One issue, end to end: build the sandbox, take the baseline, run the agent, verify outside."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agent.runner import Budget, RunResult, run_issue
from .issue import Issue
from .llm import LLM, Usage
from .sandbox.docker import DependencyInstallError, DockerSandbox
from .store import RunStore
from .verdict import Baseline, ExternalVerifier


@dataclass
class Outcome:
    result: RunResult
    patch: str
    baseline: Baseline | None
    base_commit: str
    checks: list[dict[str, Any]]
    setup_error: str = ""

    @property
    def ready_for_pr(self) -> bool:
        """Only a run the outside verifier passed, with a non-empty patch, may become a pull request."""
        return self.result.status == "resolved" and bool(self.patch.strip()) and bool(self.checks) and self.checks[-1]["passed"]


async def solve_issue(
    *,
    repo: Path,
    issue: Issue,
    llm: LLM,
    store: RunStore,
    repository: str,
    budget: Budget = Budget(),
    test_cmd: str = "python -m pytest",
    install_cmd: str = "pip install --no-cache-dir -e .",
    base_image: str = "python:3.12-slim-bookworm",
    effort: str | None = "high",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    sandbox: DockerSandbox | None = None,
    require_reproduction: bool = True,
) -> Outcome:
    """`sandbox` may be passed ready-made (benchmark tasks start from a prebuilt image)."""
    sandbox = sandbox or DockerSandbox(
        repo=repo, name=repository, test_cmd=test_cmd, install_cmd=install_cmd, base_image=base_image
    )
    try:
        await asyncio.to_thread(sandbox.build)
    except DependencyInstallError as exc:
        run_id = store.start_run(
            repository=repository, issue_number=issue.number, issue_title=issue.title,
            base_commit=sandbox.base_commit or "", provider=llm.provider, model=llm.model,
        )
        reason = "dependencies failed to install, so the agent was not started"
        store.finish_run(run_id, status="setup_failed", reason=reason, result_json={"log_tail": exc.log_tail})
        result = RunResult(run_id, "setup_failed", reason, 0, 0, Usage(cost_usd=0.0), 0.0)
        return Outcome(result, "", None, sandbox.base_commit or "", [], setup_error=exc.log_tail)

    await asyncio.to_thread(sandbox.start)
    try:
        baseline = Baseline.from_run(await asyncio.to_thread(sandbox.run_tests, []))
        if on_event:
            on_event("baseline", {"passed": baseline.passed, "failing": sorted(baseline.failing)})
        verifier = ExternalVerifier(sandbox, baseline, require_reproduction=require_reproduction)
        result = await run_issue(
            issue=issue,
            llm=llm,
            launcher=sandbox.launcher(),
            store=store,
            repository=repository,
            base_commit=sandbox.base_commit or "",
            budget=budget,
            verify=verifier,
            effort=effort,
            on_event=on_event,
        )
        patch = verifier.last_patch if result.status == "resolved" else await asyncio.to_thread(sandbox.export_patch)
        return Outcome(result, patch, baseline, sandbox.base_commit or "", verifier.checks)
    finally:
        await asyncio.to_thread(sandbox.stop)
