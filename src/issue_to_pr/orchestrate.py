"""One issue, end to end: build the sandbox, take the baseline, run the agent, verify outside.

The run is recorded from the first moment, so the viewer can show it while the
image builds. Setup is stored as steps of kind "setup" (attempt 0): the issue
as the model sees it, the image or scratch copy, and the baseline.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from .agent.runner import Budget, RunResult, run_issue
from .checks import Check, describe_baseline, read_checks, run_check
from .engines import CliEngine
from .errors import technical
from .issue import Issue, describe_left_out
from .llm import LLM, Usage
from .rules import parse_patch
from .sandbox.docker import DependencyInstallError, DockerSandbox, SandboxError
from .sandbox.local import LocalSandbox
from .store import RunStore
from .verdict import Baseline, ExternalVerifier

Sandbox = DockerSandbox | LocalSandbox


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

    @property
    def review(self) -> list[dict[str, Any]]:
        """Existing tests the verified patch changes: the pull request opens, but a person must check these first."""
        return list(self.checks[-1].get("review") or []) if self.ready_for_pr else []


def _baseline_text(baseline: Baseline) -> str:
    failing = sorted(baseline.failing)
    text = f"{baseline.passed} passed, " + (f"{len(failing)} already failing" if failing else "none already failing")
    if baseline.collection_errors:
        text += f", {len(baseline.collection_errors)} collection error(s)"
    return text


async def solve_issue(
    *,
    repo: Path,
    issue: Issue,
    llm: LLM | None,
    store: RunStore,
    repository: str,
    budget: Budget = Budget(),
    test_cmd: str = "python -m pytest",
    install_cmd: str = "pip install --no-cache-dir -e .",
    base_image: str = "python:3.15-slim-trixie",
    effort: str | None = "high",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    sandbox: Sandbox | None = None,
    require_reproduction: bool = True,
    run_id: str | None = None,
    should_stop: Callable[[], bool] | None = None,
    describe_error: Callable[[BaseException], str] | None = None,
    engine: CliEngine | None = None,
    start_patch: str = "",
) -> Outcome:
    """`sandbox` may be passed ready-made: a benchmark task's prebuilt image, or a LocalSandbox.

    `run_id` continues a run the caller already stored (the viewer queues runs);
    `should_stop` is checked between setup phases and before every model call.
    `engine` drives the agent with the user's own CLI (claude-cli, codex-cli) instead of `llm`;
    the sandbox, the baseline and the verdict are the same either way.
    `start_patch` (a revision: the pull request's current change against its base) is applied to the
    agent's workspace after the baseline is taken on the base, so the verdict is computed again on the
    whole change, from the base, exactly as for a first run.
    """
    driver: Any = engine if engine is not None else llm
    if driver is None:
        raise ValueError("solve_issue needs a model (llm) or a CLI engine")
    sandbox = sandbox or DockerSandbox(
        repo=repo, name=repository, test_cmd=test_cmd, install_cmd=install_cmd, base_image=base_image
    )
    if run_id is None:
        run_id = store.start_run(
            repository=repository, issue_number=issue.number, issue_title=issue.title,
            base_commit="", provider=driver.provider, model=driver.model,
        )
    else:
        store.update_run(run_id, status="running", provider=driver.provider, model=driver.model)
    seq = store.last_seq(run_id)

    def setup(name: str, summary: str, **kw: Any) -> None:
        nonlocal seq
        seq += 1
        store.add_step(run_id, seq, 0, "setup", name, summary=summary, **kw)
        if on_event:
            on_event("setup", {"seq": seq, "name": name, "summary": summary, "is_error": kw.get("is_error", False)})

    def stopped(phase: str) -> Outcome:
        reason = f"stopped on request {phase}"
        store.finish_run(run_id, status="stopped", reason=reason, result_json={"stopped_during": phase}, cost_usd=0.0)
        result = RunResult(run_id, "stopped", reason, 0, 0, Usage(cost_usd=0.0), 0.0)
        return Outcome(result, "", None, sandbox.base_commit or "", [])

    def wants_stop() -> bool:
        return bool(should_stop and should_stop())

    try:
        summary = f"issue #{issue.number} as the model will see it"
        if issue.left_out:
            summary += "; " + describe_left_out(issue.left_out)
        setup(
            "issue", summary,
            arguments={"sandbox": sandbox.kind, "repository": repository, "number": issue.number,
                       "comments": len(issue.comments), "comments_left_out": list(issue.left_out)},
            result=issue.as_prompt(),
        )
        if wants_stop():
            return stopped("before the sandbox was built")
        t0 = time.perf_counter()
        try:
            await asyncio.to_thread(sandbox.build)
        except DependencyInstallError as exc:
            setup("image", "dependencies failed to install", is_error=True, result=exc.log_tail,
                  ms=(time.perf_counter() - t0) * 1000)
            reason = "dependencies failed to install, so the agent was not started"
            store.finish_run(run_id, status="setup_failed", reason=reason, result_json={"log_tail": exc.log_tail},
                             base_commit=sandbox.base_commit or "", cost_usd=0.0)
            result = RunResult(run_id, "setup_failed", reason, 0, 0, Usage(cost_usd=0.0), 0.0)
            return Outcome(result, "", None, sandbox.base_commit or "", [], setup_error=exc.log_tail)
        ms = (time.perf_counter() - t0) * 1000
        if sandbox.kind == "docker":
            what = "reused the image built earlier for this code" if sandbox.reused else f"built the image in {ms / 1000:.0f} s"
            setup("image", what, arguments={"image": getattr(sandbox, "image", None)}, ms=ms)
        else:
            setup("image", "copied the files at HEAD into a scratch repository (nothing is isolated)", ms=ms)
        store.update_run(run_id, base_commit=sandbox.base_commit or "")
        if wants_stop():
            return stopped("before the baseline")

        await asyncio.to_thread(sandbox.start)
        try:
            t0 = time.perf_counter()
            baseline = Baseline.from_run(await asyncio.to_thread(sandbox.run_tests, []))
            setup("baseline", _baseline_text(baseline), ms=(time.perf_counter() - t0) * 1000,
                  arguments={"passed": baseline.passed, "failing": sorted(baseline.failing),
                             "collection_errors": list(baseline.collection_errors)})
            if on_event:
                on_event("baseline", {"passed": baseline.passed, "failing": sorted(baseline.failing)})
            checks, problem = read_checks(await asyncio.to_thread(sandbox.read_text, "pyproject.toml"))
            check_baseline: list[dict[str, Any]] = []
            if checks or problem:
                t0 = time.perf_counter()
                check_baseline = [await asyncio.to_thread(run_check, sandbox, c) for c in checks]
                setup("checks", describe_baseline(check_baseline, problem), ms=(time.perf_counter() - t0) * 1000,
                      is_error=bool(problem), arguments={"checks": check_baseline, "problem": problem})
            if start_patch.strip():
                applied = await asyncio.to_thread(sandbox.apply_patch, start_patch)
                if applied.returncode != 0:
                    raise SandboxError("the pull request's current change does not apply to its base: "
                                       + (applied.stderr or "")[-300:])
                changed = sorted({f.path for f in parse_patch(start_patch)})
                setup("start", f"the pull request's current change, applied before the agent started "
                               f"({len(changed)} file(s))", arguments={"files": changed}, result=start_patch[:20000])
            if wants_stop():
                return stopped("after the baseline, before the agent started")
            verifier = ExternalVerifier(sandbox, baseline, require_reproduction=require_reproduction,
                                        repo_checks=[Check(r["name"], r["command"]) for r in check_baseline],
                                        checks_before={r["name"]: r["passed"] for r in check_baseline})
            run = engine.run if engine is not None else partial(run_issue, llm=llm)
            result = await run(
                issue=issue,
                launcher=sandbox.launcher(),
                store=store,
                repository=repository,
                base_commit=sandbox.base_commit or "",
                budget=budget,
                verify=verifier,
                effort=effort,
                on_event=on_event,
                run_id=run_id,
                should_stop=should_stop,
                describe_error=describe_error,
            )
            patch = verifier.last_patch if result.status == "resolved" else await asyncio.to_thread(sandbox.export_patch)
            # Keep the exact patch the verdict was computed on, so it can be downloaded and applied as is.
            store.merge_result(run_id, {"patch": patch, "sandbox": sandbox.kind})
            return Outcome(result, patch, baseline, sandbox.base_commit or "", verifier.checks)
        finally:
            # Called directly, not through a worker thread: while the interpreter shuts down no new
            # thread work is accepted, and the container must be removed even then.
            sandbox.stop()
    except Exception as exc:
        run = store.run(run_id)
        if run is not None and run["status"] in ("queued", "running"):
            reason = describe_error(exc) if describe_error else f"{type(exc).__name__}: {exc}"
            kept = json.loads(run["result_json"]) if run.get("result_json") else {}
            store.finish_run(run_id, status="error", reason=reason, result_json={**kept, "error": technical(exc)})
        raise
