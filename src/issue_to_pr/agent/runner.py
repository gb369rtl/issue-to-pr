"""The agent loop for one issue.

The model sees only the MCP tools (repo, shell, tests) plus two control tools
the runner owns: submit and give_up. A submission is checked by a verifier the
runner supplies; the model's own claim that tests pass is never taken as fact.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field
from typing import Any

from mcp import Client

from ..errors import technical
from ..issue import Issue
from ..llm import LLM, ToolResult, ToolResultsMessage, ToolSpec, Usage, UserMessage
from ..review import describe as describe_review
from ..store import RunStore
from .launch import SERVERS, Launcher
from .prompts import CONTROL_TOOLS, SYSTEM

MAX_RESULT_CHARS = 30_000
MAX_NUDGES = 3


@dataclass(frozen=True)
class Budget:
    """Hard limits for one run. Dollars and wall time are the main caps."""

    max_usd: float | None = 5.0
    max_seconds: float = 20 * 60
    max_steps_per_attempt: int = 120
    max_attempts: int = 3
    max_total_tokens: int | None = 6_000_000
    # Also stop when the next model call would probably pass max_usd: the spend so far plus the
    # last call's cost (the conversation only grows, so the next call rarely costs less). Used where
    # the money is someone else's, as in the GitHub Action, so the cap is a ceiling, not a trigger.
    stop_before_cap: bool = False


@dataclass(frozen=True)
class Submission:
    attempt: int
    plan: str
    reproducing_test: str
    summary: str


@dataclass(frozen=True)
class Verdict:
    passed: bool
    problem: str = ""
    details: dict[str, Any] = field(default_factory=dict)


Verifier = Callable[[Submission, dict[str, Client]], Awaitable[Verdict]]


@dataclass
class RunResult:
    run_id: str
    status: str  # resolved | gave_up | failed | out_of_budget | refused | stopped | error | setup_failed
    reason: str
    attempts: int
    tool_calls: int
    usage: Usage
    duration_s: float
    diff: str = ""
    files: list[dict[str, Any]] = field(default_factory=list)
    submission: Submission | None = None
    verdict: Verdict | None = None

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["usage"] = asdict(self.usage)
        return data


def result_text(result: Any) -> str:
    """What the model sees from an MCP tool result: the structured content as JSON, else the text."""
    if result.structured_content is not None:
        text = json.dumps(result.structured_content, ensure_ascii=False)
    else:
        text = "\n".join(getattr(block, "text", "") for block in result.content)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + f"\n[result cut at {MAX_RESULT_CHARS} characters]"
    return text


async def verify_in_sandbox(submission: Submission, clients: dict[str, Client]) -> Verdict:
    """Stage 2 check: the reproducing test passes and nothing in the suite fails.

    Stage 4 replaces this with a verdict computed outside the sandbox.
    """
    tests = clients["testrunner"]
    repro = (await tests.call_tool("run_tests", {"selection": [submission.reproducing_test]})).structured_content
    if repro is None or submission.reproducing_test not in repro.get("passed", []):
        return Verdict(False, f"The reproducing test {submission.reproducing_test} does not pass.", {"repro": repro})
    suite = (await tests.call_tool("run_tests", {})).structured_content or {}
    broken = [f["nodeid"] for f in suite.get("failed", [])] + [e["nodeid"] for e in suite.get("collection_errors", [])]
    if broken:
        return Verdict(False, "These tests fail: " + ", ".join(broken[:20]), {"suite": suite})
    return Verdict(True, "", {"passed": len(suite.get("passed", []))})


async def run_issue(
    *,
    issue: Issue,
    llm: LLM,
    launcher: Launcher,
    store: RunStore,
    repository: str,
    base_commit: str,
    budget: Budget = Budget(),
    verify: Verifier = verify_in_sandbox,
    effort: str | None = "high",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    run_id: str | None = None,
    should_stop: Callable[[], bool] | None = None,
    describe_error: Callable[[BaseException], str] | None = None,
) -> RunResult:
    """Run the agent on one issue.

    `run_id` continues a run already in the store (the orchestrator records the
    sandbox setup first); otherwise a new run is created. `should_stop` is
    checked before every model call: when it returns true the run ends as
    "stopped" with the work so far recorded. `describe_error` turns an
    exception into the reason stored with an "error" status (the viewer
    passes one that writes a sentence); the technical line is kept too.
    """
    emit = on_event or (lambda kind, data: None)
    if run_id is None:
        run_id = store.start_run(
            repository=repository,
            issue_number=issue.number,
            issue_title=issue.title,
            base_commit=base_commit,
            provider=llm.provider,
            model=llm.model,
        )
    else:
        store.update_run(run_id, status="running", base_commit=base_commit, provider=llm.provider, model=llm.model)
    started = time.monotonic()
    # The running total starts as the kind of money this model spends, so that adding a local model's free
    # answers to it stays "local" instead of turning into "mixed".
    usage = (Usage(cost_usd=0.0, cost_source="local", billing="local") if llm.provider == "local"
             else Usage(cost_usd=0.0, cost_source="price_table"))
    seq = store.last_seq(run_id)
    attempt = 1
    steps_in_attempt = 0
    tool_calls = 0
    nudges = 0
    last_call_usd = 0.0
    status, reason = "error", ""
    submission: Submission | None = None
    verdict: Verdict | None = None
    diff_text, files = "", []

    def step(kind: str, name: str | None, **kw: Any) -> None:
        nonlocal seq
        seq += 1
        store.add_step(run_id, seq, attempt, kind, name, **kw)
        emit(kind, {"seq": seq, "attempt": attempt, "name": name, **{k: v for k, v in kw.items() if k != "result"}})

    try:
        async with AsyncExitStack() as stack:
            clients: dict[str, Client] = {}
            for name in SERVERS:
                clients[name] = await stack.enter_async_context(Client(launcher.params(name)))
            routes: dict[str, Client] = {}
            specs: list[ToolSpec] = []
            for name in SERVERS:
                for tool in (await clients[name].list_tools()).tools:
                    routes[tool.name] = clients[name]
                    specs.append(ToolSpec(tool.name, tool.description or "", tool.input_schema))
            # A stable tool order keeps the provider's prompt cache valid across calls.
            tools = sorted(specs, key=lambda t: t.name) + list(CONTROL_TOOLS)
            messages: list[Any] = [UserMessage(issue.as_prompt())]
            step("config", "limits", arguments={**asdict(budget), "effort": effort, "model": llm.spec, "tools": [t.name for t in tools]})

            while True:
                if should_stop is not None and should_stop():
                    status, reason = "stopped", "stopped on request before it finished"
                    break
                elapsed = time.monotonic() - started
                if elapsed > budget.max_seconds:
                    status, reason = "out_of_budget", f"time limit of {budget.max_seconds:.0f} s reached"
                    break
                if budget.max_usd is not None and usage.cost_usd is not None and usage.cost_usd >= budget.max_usd:
                    status, reason = "out_of_budget", f"cost limit of ${budget.max_usd:.2f} reached"
                    break
                if (budget.stop_before_cap and budget.max_usd is not None and usage.cost_usd is not None
                        and usage.cost_usd + last_call_usd > budget.max_usd):
                    status, reason = "out_of_budget", (
                        f"cost limit of ${budget.max_usd:.2f} reached: ${usage.cost_usd:.4f} spent, and the next "
                        f"call would pass the limit (the last one cost ${last_call_usd:.4f})")
                    break
                total_tokens = usage.input_tokens + usage.output_tokens + usage.cache_read_tokens + usage.cache_write_tokens
                if budget.max_total_tokens is not None and total_tokens >= budget.max_total_tokens:
                    status, reason = "out_of_budget", f"token limit of {budget.max_total_tokens} reached"
                    break
                if steps_in_attempt >= budget.max_steps_per_attempt:
                    if attempt >= budget.max_attempts:
                        status, reason = "out_of_budget", f"step limit reached on the last attempt ({attempt})"
                        break
                    attempt += 1
                    steps_in_attempt = 0
                    messages.append(
                        UserMessage(
                            f"You used all {budget.max_steps_per_attempt} tool calls of that attempt without "
                            f"submitting. Attempt {attempt} of {budget.max_attempts} starts now; aim to submit sooner."
                        )
                    )

                response = await asyncio.to_thread(
                    llm.complete, system=SYSTEM, messages=messages, tools=tools, effort=effort
                )
                usage = usage + response.usage
                last_call_usd = response.usage.cost_usd or 0.0
                step(
                    "model",
                    response.model,
                    result=response.text,
                    summary=f"{response.stop}; {len(response.tool_calls)} tool call(s)",
                    ms=response.latency_ms,
                    input_tokens=response.usage.input_tokens + response.usage.cache_read_tokens + response.usage.cache_write_tokens,
                    output_tokens=response.usage.output_tokens,
                    cost_usd=response.usage.cost_usd,
                )
                messages.append(response.message)

                if response.stop == "refusal":
                    status, reason = "refused", "the model declined the request"
                    break
                if not response.tool_calls:
                    nudges += 1
                    if nudges > MAX_NUDGES:
                        status, reason = "failed", "the model stopped without submitting or giving up"
                        break
                    messages.append(UserMessage("Continue with your tools, or call submit or give_up to finish."))
                    continue

                results: list[ToolResult] = []
                control = None
                for call in response.tool_calls:
                    if call.name in ("submit", "give_up"):
                        if control is not None:
                            # Only one finishing call per turn counts; every call still needs a result.
                            results.append(ToolResult(control.id, control.name, "Ignored: one submit or give_up per turn."))
                        control = call
                        continue
                    t0 = time.perf_counter()
                    client = routes.get(call.name)
                    if client is None:
                        text, is_error = f"unknown tool {call.name!r}", True
                    else:
                        result = await client.call_tool(call.name, call.arguments)
                        text, is_error = result_text(result), bool(result.is_error)
                    ms = (time.perf_counter() - t0) * 1000
                    tool_calls += 1
                    steps_in_attempt += 1
                    step("tool", call.name, arguments=call.arguments, result=text, summary=text[:200], is_error=is_error, ms=ms)
                    results.append(ToolResult(call.id, call.name, text, is_error))

                finished = False
                if control is not None:
                    if control.name == "give_up":
                        status, reason = "gave_up", str(control.arguments.get("reason", ""))
                        results.append(ToolResult(control.id, control.name, "Stopping. Thank you."))
                        step("control", "give_up", arguments=control.arguments)
                        finished = True
                    else:
                        submission = Submission(
                            attempt=attempt,
                            plan=str(control.arguments.get("plan", "")),
                            reproducing_test=str(control.arguments.get("reproducing_test", "")),
                            summary=str(control.arguments.get("summary", "")),
                        )
                        t0 = time.perf_counter()
                        verdict = await verify(submission, clients)
                        review = verdict.details.get("review") or []
                        if not verdict.passed:
                            summary = verdict.problem[:200]
                        else:
                            summary = ("passed; needs review: " + describe_review(review))[:200] if review else "passed"
                        step(
                            "verify",
                            "submit",
                            arguments=control.arguments,
                            result=json.dumps({"passed": verdict.passed, "problem": verdict.problem, "details": verdict.details}),
                            summary=summary,
                            is_error=not verdict.passed,
                            ms=(time.perf_counter() - t0) * 1000,
                        )
                        if verdict.passed:
                            status, reason = "resolved", ""
                            done_text = "Verified by the runner. Done."
                            if review:
                                done_text += f" {describe_review(review)} A person will review those changes before merging."
                            results.append(ToolResult(control.id, control.name, done_text))
                            finished = True
                        elif attempt >= budget.max_attempts:
                            status, reason = "failed", verdict.problem
                            results.append(ToolResult(control.id, control.name, verdict.problem, True))
                            finished = True
                        else:
                            attempt += 1
                            steps_in_attempt = 0
                            results.append(
                                ToolResult(
                                    control.id,
                                    control.name,
                                    f"The runner's check failed: {verdict.problem}\n"
                                    f"Attempt {attempt} of {budget.max_attempts} starts now. Fix it, verify, submit again.",
                                    True,
                                )
                            )
                messages.append(ToolResultsMessage(tuple(results)))
                if finished:
                    break

            final = (await clients["repo"].call_tool("diff", {})).structured_content or {}
            diff_text, files = final.get("diff", ""), final.get("files", [])
    except Exception as exc:  # recorded, then re-raised so callers see it too
        status = "error"
        reason = describe_error(exc) if describe_error else f"{type(exc).__name__}: {exc}"
        _finish(store, run_id, status, reason, attempt, tool_calls, usage, started, diff_text, files, submission, verdict,
                error=technical(exc))
        raise

    return _finish(store, run_id, status, reason, attempt, tool_calls, usage, started, diff_text, files, submission, verdict)


def _finish(store, run_id, status, reason, attempt, tool_calls, usage, started, diff_text, files, submission, verdict,
            error: str = "") -> RunResult:
    result = RunResult(
        run_id=run_id,
        status=status,
        reason=reason,
        attempts=attempt,
        tool_calls=tool_calls,
        usage=usage,
        duration_s=round(time.monotonic() - started, 2),
        diff=diff_text,
        files=files,
        submission=submission,
        verdict=verdict,
    )
    store.finish_run(
        run_id,
        status=status,
        reason=reason,
        attempts=attempt,
        tool_calls=tool_calls,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read=usage.cache_read_tokens,
        cache_write=usage.cache_write_tokens,
        cost_usd=usage.cost_usd,
        duration_s=result.duration_s,
        result_json={**result.to_json(), **({"error": error} if error else {})},
    )
    return result
