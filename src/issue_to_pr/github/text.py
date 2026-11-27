"""The pull request body and the failure comment.

Both are built from fields the runner controls. Anything the model wrote (its
plan, its reason for giving up) is shown as plain text inside a code block,
where links and images do not render, and is capped. A model steered by an
issue therefore cannot make the PR fetch a URL, ping people, or hide text.
"""

from __future__ import annotations

from typing import Any

from ..orchestrate import Outcome

MODEL_TEXT_LIMIT = 1500


def quoted(text: str, limit: int = MODEL_TEXT_LIMIT) -> str:
    text = (text or "").strip()
    if len(text) > limit:
        text = text[:limit] + " [cut]"
    # Break any fence the text contains so it cannot close the block early.
    text = text.replace("```", "'''")
    return f"```text\n{text}\n```"


def _cost(outcome: Outcome) -> str:
    cost = outcome.result.usage.cost_usd
    return f"${cost:.2f}" if cost is not None else "not known (model missing from the price table)"


def _files(outcome: Outcome) -> str:
    return ", ".join(f"`{f['path']}` (+{f['added']} −{f['removed']})" for f in outcome.result.files) or "none"


def pr_title(number: int, issue_title: str) -> str:
    return f"Fix #{number}: {issue_title[:180]}" if number else f"Fix: {issue_title[:180]}"


def pr_body(
    *,
    number: int,
    issue_title: str,
    outcome: Outcome,
    model: str,
    max_attempts: int,
    verified_in: str = "a fresh container",
) -> str:
    """A change notice: reason, reproduced by, change, verified by, limits used.

    `verified_in` names where the verdict was replayed; the viewer's local
    sandbox says "a fresh copy" rather than claim a container.
    """
    check = outcome.checks[-1]
    sub = outcome.result.submission
    before = check["before"]["failed"][0] if check["before"]["failed"] else {}
    already = check.get("baseline_failing") or []
    suite = f"whole suite {check['suite_passed']} passed, no new failures"
    if already:
        suite += f" ({len(already)} already failing before this change, left out of the verdict)"
    if check.get("flaky"):
        suite += f"; flaky on re-run: {', '.join(f'`{t}`' for t in check['flaky'])}"
    files = ["| File | Added | Removed |", "|---|---:|---:|"] + [
        f"| `{f['path']}` | {f['added']} | {f['removed']} |" for f in outcome.result.files
    ]
    return "\n".join(
        [
            "> [!NOTE]",
            "> Opened as a draft by issue-to-pr. A person reviews and merges.",
            "",
            *([f"Fixes #{number}.", ""] if number else []),
            f"**Reason for change:** {issue_title[:200]}",
            "",
            f"**Reproduced by:** `{check['reproducing_test']}` failed before the change with "
            f"`{before.get('exception') or 'an error'}`:",
            "",
            quoted(before.get("message") or "", limit=600),
            "",
            "**Change**",
            "",
            *files,
            "",
            f"**Verified by:** {verified_in} built from base commit `{outcome.base_commit[:12]}`. "
            f"The reproducing test passes after the change; {suite}.",
            "",
            f"**Limits used:** attempt {outcome.result.attempts} of {max_attempts} · "
            f"{outcome.result.tool_calls} tool calls · {_cost(outcome)} · model `{model}`",
            "",
            "**The agent's plan**, written by the model and shown as plain text:",
            "",
            quoted(sub.plan if sub else ""),
            "",
            f"Run `{outcome.result.run_id}`",
        ]
    )


def failure_comment(*, outcome: Outcome, model: str, label: str | None) -> str:
    """What the issue is told when there is no verified fix. With no label (a run started
    from the viewer), the sentence about removing it is left out."""
    r = outcome.result
    if outcome.setup_error:
        detail = "The repository's dependencies failed to install, so the agent was not started."
        tail = quoted(outcome.setup_error[-1200:])
    else:
        detail = f"Status: `{r.status}`. The runner's reason:"
        tail = quoted(r.reason or "none given")
    tried = r.submission.plan if r.submission else ""
    parts = [
        "issue-to-pr could not produce a verified fix for this issue.",
        "",
        detail,
        "",
        tail,
        "",
        f"Attempts: {r.attempts} · tool calls: {r.tool_calls} · model: `{model}` · cost: {_cost(outcome)}",
    ]
    if tried:
        parts += ["", "What the agent last tried, written by the model:", "", quoted(tried)]
    parts += ["", "No pull request was opened." + (f" The `{label}` label has been removed." if label else "")]
    return "\n".join(parts)


def summary_of(outcome: Outcome) -> dict[str, Any]:
    return {"status": outcome.result.status, "ready_for_pr": outcome.ready_for_pr, "run_id": outcome.result.run_id}
