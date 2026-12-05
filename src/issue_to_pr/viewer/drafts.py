"""What a stored run would post to GitHub: the pull-request draft, or the comment on the issue.

The text comes from the same functions the GitHub App uses (`github/text.py`),
fed from the run store instead of a live outcome, so the viewer shows exactly
what the App would send.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..agent.runner import RunResult, Submission
from ..github.text import failure_comment, pr_body, pr_title
from ..llm import Usage
from ..orchestrate import Outcome

# Statuses the GitHub App answers with a comment. An error posts nothing, and a stopped run never reaches GitHub.
COMMENTED = ("failed", "gave_up", "out_of_budget", "refused", "setup_failed")


@dataclass(frozen=True)
class Draft:
    kind: str  # "pull_request" | "comment" | "none"
    title: str
    body: str
    note: str = ""


def _checks(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for s in steps:
        if s["kind"] != "verify":
            continue
        try:
            v = json.loads(s["result"] or "{}")
        except json.JSONDecodeError:
            continue
        # "passed" last: the verdict's own flag wins over a count of the same name in older details.
        out.append({"attempt": s["attempt"], **(v.get("details") or {}), "passed": bool(v.get("passed"))})
    return out


def outcome_of(run: dict[str, Any], steps: list[dict[str, Any]]) -> Outcome:
    """Rebuild the orchestrator's outcome from the run row, its stored result and its verify steps."""
    result = json.loads(run["result_json"]) if run.get("result_json") else {}
    usage = Usage(
        input_tokens=run.get("input_tokens") or 0,
        output_tokens=run.get("output_tokens") or 0,
        cache_read_tokens=run.get("cache_read") or 0,
        cache_write_tokens=run.get("cache_write") or 0,
        cost_usd=run.get("cost_usd"),
        cost_source="local" if run.get("provider") == "local" else "unknown",
        billing="local" if run.get("provider") == "local" else "api",
    )
    sub = result.get("submission")
    submission = None
    if sub:
        submission = Submission(
            attempt=sub.get("attempt", 0), plan=sub.get("plan", ""),
            reproducing_test=sub.get("reproducing_test", ""), summary=sub.get("summary", ""),
        )
    rr = RunResult(
        run_id=run["id"],
        status=run["status"],
        reason=run.get("reason") or "",
        attempts=run.get("attempts") or 0,
        tool_calls=run.get("tool_calls") or 0,
        usage=usage,
        duration_s=run.get("duration_s") or 0.0,
        diff=result.get("diff", ""),
        files=result.get("files", []),
        submission=submission,
    )
    return Outcome(
        result=rr,
        patch=result.get("patch") or "",
        baseline=None,
        base_commit=run.get("base_commit") or "",
        checks=_checks(steps),
        setup_error=result.get("log_tail") or "",
    )


def _independent(check: dict[str, Any]) -> bool:
    """A check from the outside verifier (it names the reproducing test and its run before the fix)."""
    return check.get("stage") == "suite" and "reproducing_test" in check and "before" in check


def draft_for(run: dict[str, Any], steps: list[dict[str, Any]], sandbox: str | None) -> Draft:
    status = run["status"]
    config = next((json.loads(s["arguments"] or "{}") for s in steps if s["kind"] == "config"), {})
    model = config.get("model") or f"{run.get('provider')}:{run.get('model')}"
    max_attempts = config.get("max_attempts") or 3
    if status in ("queued", "running"):
        return Draft("none", "", "", "The draft appears here when the run finishes.")
    if status == "stopped":
        return Draft("none", "", "", "A stopped run produces no pull request and no comment.")
    if status == "skipped":
        result = json.loads(run["result_json"]) if run.get("result_json") else {}
        return Draft("comment", "", result.get("comment") or "", "Someone was already on this issue, so the GitHub App "
                     "posted this instead of starting a run.")
    if status == "error":
        return Draft("none", "", "", "The run ended on an error. The GitHub App posts nothing in that case; the error is above.")
    outcome = outcome_of(run, steps)
    if status == "resolved":
        if not outcome.checks or not _independent(outcome.checks[-1]) or not outcome.patch.strip():
            return Draft("none", "", "", "No pull-request draft: this run was only checked inside the agent's own workspace, "
                                         "so the runner would not open a pull request from it.")
        where = "a fresh copy on this machine (local sandbox, no isolation)" if sandbox == "local" else "a fresh container"
        body = pr_body(number=run.get("issue_number") or 0, issue_title=run.get("issue_title") or "", outcome=outcome,
                       model=model, max_attempts=max_attempts, verified_in=where)
        return Draft("pull_request", pr_title(run.get("issue_number") or 0, run.get("issue_title") or ""), body)
    if status in COMMENTED:
        return Draft("comment", "", failure_comment(outcome=outcome, model=model, label=None))
    return Draft("none", "", "", "")
