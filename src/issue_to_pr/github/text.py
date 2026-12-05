"""The pull request body and the failure comment.

Both are built from fields the runner controls. Anything the model wrote (its
plan, its reason for giving up) is shown as plain text inside a code block,
where links and images do not render, and is capped. A model steered by an
issue therefore cannot make the PR fetch a URL, ping people, or hide text.
"""

from __future__ import annotations

from typing import Any

from ..costs import NO_API_COST
from ..orchestrate import Outcome
from ..review import describe

MODEL_TEXT_LIMIT = 1500


def quoted(text: str, limit: int = MODEL_TEXT_LIMIT) -> str:
    text = (text or "").strip()
    if len(text) > limit:
        text = text[:limit] + " [cut]"
    # Break any fence the text contains so it cannot close the block early.
    text = text.replace("```", "'''")
    return f"```text\n{text}\n```"


def _cost(outcome: Outcome) -> str:
    if outcome.result.usage.billing == "local":
        return NO_API_COST
    cost = outcome.result.usage.cost_usd
    if cost is None:
        return "not known (model missing from the price table)"
    # Cents for most runs; a run that cost less than a cent (Claude Haiku 5.5 on a small issue) is not "$0.00".
    return f"${cost:.2f}" if cost >= 0.01 or cost == 0 else f"${cost:.4f}"


def _files(outcome: Outcome) -> str:
    return ", ".join(f"`{f['path']}` (+{f['added']} −{f['removed']})" for f in outcome.result.files) or "none"


def diff_block(lines: list[str]) -> str:
    """Changed lines as a diff code block that the text cannot close early."""
    text = "\n".join(lines).replace("```", "'''")
    return f"```diff\n{text}\n```"


def _name(item: dict[str, Any]) -> str:
    return str(item.get("test") or "").replace("`", "'")[:200]


def _review_warning(review: list[dict[str, Any]]) -> list[str]:
    """The alert at the top of a pull request whose patch changes existing tests."""
    lines = [
        "> [!WARNING]",
        "> **Needs review: this change edits existing tests.** A fix sometimes has to, but a rewritten "
        "expectation is also how a wrong fix gets a green suite. Check each one below before merging.",
    ]
    for item in review:
        what = "edited" if item.get("edited") else "not edited"
        if item.get("original_fails"):
            what += "; its original version fails against the patched code"
        lines.append(f"> - `{_name(item)}`: {what}")
    return lines + [""]


def _review_detail(review: list[dict[str, Any]]) -> list[str]:
    """Each changed test with its changed lines and, if it has one, the original version's failure."""
    out = ["**Existing tests changed**", "", describe(review), ""]
    for item in review:
        out += [f"`{_name(item)}`", ""]
        if item.get("lines"):
            out += [diff_block(item["lines"]), ""]
        if item.get("original_fails"):
            out += ["Its original version, run against the patched code:", "",
                    quoted(item.get("failure") or "failed", limit=600), ""]
    return out


def _flags_warning(flags: list[dict[str, Any]]) -> list[str]:
    """The caution box for added lines that run commands, evaluate code, load pickles or open connections."""
    lines = ["> [!CAUTION]",
             "> **Check these lines before merging: the change adds code that " + ", ".join(sorted({str(f["kind"]) for f in flags}))
             + ".** The sandbox had no network while the agent worked, but this code would run later, in CI or in "
             "production. A fix can need it; a person decides."]
    for f in flags[:20]:
        text = str(f.get("text") or "").replace("`", "'")[:120]
        lines.append(f"> - `{f['path']}` line {f['line']}, {f['kind']}: `{text}`")
    if len(flags) > 20:
        lines.append(f"> - and {len(flags) - 20} more")
    return lines + [""]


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
    note: str = "Opened as a draft by issue-to-pr. A person reviews and merges.",
    lead: list[str] | None = None,
    extra: list[str] | None = None,
) -> str:
    """A change notice: reason, reproduced by, change, verified by, limits used.

    `verified_in` names where the verdict was replayed; the viewer's local
    sandbox says "a fresh copy" rather than claim a container. `note` is the
    line in the box at the top; `lead` goes just under it and `extra` after the
    limits (the GitHub Action adds the verdict, the test command, the cost on
    the user's own key and the workflow run). All of them are runner text.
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
    imports = check.get("imports") or {}
    if imports.get("files") and not imports.get("problems"):
        suite += "; every changed source file compiles and imports, with no unknown name or module attribute on an added line"
    passed_checks = [c["name"] for c in check.get("checks") or [] if c.get("after") == "passed"]
    left_out = [c["name"] for c in check.get("checks") or [] if c.get("before") == "failed"]
    if passed_checks:
        suite += f"; the repository's own checks pass: {', '.join(f'`{n}`' for n in passed_checks)}"
    if left_out:
        suite += f" ({', '.join(f'`{n}`' for n in left_out)} already failed before this change, so not run)"
    files = ["| File | Added | Removed |", "|---|---:|---:|"] + [
        f"| `{f['path']}` | {f['added']} | {f['removed']} |" for f in outcome.result.files
    ]
    review = list(check.get("review") or [])
    flags = list(check.get("flags") or [])
    return "\n".join(
        [
            "> [!NOTE]",
            f"> {note}",
            "",
            *(_review_warning(review) if review else []),
            *(_flags_warning(flags) if flags else []),
            *([*lead, ""] if lead else []),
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
            *(_review_detail(review) if review else []),
            f"**Verified by:** {verified_in} built from base commit `{outcome.base_commit[:12]}`. "
            f"The reproducing test passes after the change; {suite}.",
            "",
            f"**Limits used:** attempt {outcome.result.attempts} of {max_attempts} · "
            f"{outcome.result.tool_calls} tool calls · {_cost(outcome)} · model `{model}`",
            "",
            *([*extra, ""] if extra else []),
            "**The agent's plan**, written by the model and shown as plain text:",
            "",
            quoted(sub.plan if sub else ""),
            "",
            f"Run `{outcome.result.run_id}`",
        ]
    )


def failure_comment(*, outcome: Outcome, model: str, label: str | None, headline: str = "",
                    extra: list[str] | None = None) -> str:
    """What the issue is told when there is no verified fix. With no label (a run started
    from the viewer), the sentence about removing it is left out. `headline` replaces the
    first sentence (the GitHub Action says why it stopped in plain words); `extra` lines go
    after the attempts line."""
    r = outcome.result
    if outcome.setup_error:
        detail = "The repository's dependencies failed to install, so the agent was not started."
        tail = quoted(outcome.setup_error[-1200:])
    else:
        detail = f"Status: `{r.status}`. The runner's reason:"
        tail = quoted(r.reason or "none given")
    tried = r.submission.plan if r.submission else ""
    parts = [
        headline or "issue-to-pr could not produce a verified fix for this issue.",
        "",
        detail,
        "",
        tail,
        "",
        f"Attempts: {r.attempts} · tool calls: {r.tool_calls} · model: `{model}` · cost: {_cost(outcome)}",
        *(["", *extra] if extra else []),
    ]
    if tried:
        parts += ["", "What the agent last tried, written by the model:", "", quoted(tried)]
    parts += ["", "No pull request was opened." + (f" The `{label}` label has been removed." if label else "")]
    return "\n".join(parts)


def summary_of(outcome: Outcome) -> dict[str, Any]:
    return {"status": outcome.result.status, "ready_for_pr": outcome.ready_for_pr, "run_id": outcome.result.run_id}
