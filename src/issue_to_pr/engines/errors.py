"""A CLI engine's failures, as one plain sentence each, telling a rate limit from a bad login.

The incumbent gets these wrong in ways people report: a setup token "rejected with 401 in the
action, while the same account authenticates fine locally", reported as `subtype: "success"`
with `is_error: true`, and "a 429, not a 401" (anthropics/claude-code-action#1614); a valid key
failing with "Credit balance is too low" and no hint about why (#1053). So the structured
signals come first: Claude Code's `system/api_retry` events carry the HTTP status and an error
category (https://code.claude.com/docs/en/headless). A 429 is a rate limit whatever the text
says. Only then is the text read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .config import BINARIES, INSTALL


@dataclass(frozen=True)
class EngineFailure:
    kind: str  # auth | rate_limit | usage_limit | billing | on_hold | overloaded | not_installed | config | crashed
    sentence: str


class EngineError(RuntimeError):
    """A CLI engine could not run, said in a sentence for a person (the issue comment, the terminal)."""

    def __init__(self, failure: EngineFailure) -> None:
        super().__init__(failure.sentence)
        self.kind = failure.kind
        self.sentence = failure.sentence


def not_installed(engine: str) -> EngineFailure:
    command = BINARIES.get(engine, engine)
    return EngineFailure("not_installed", f"`{command}` is not installed here, or not on PATH. Install the official "
                                          f"CLI ({INSTALL.get(engine, '')}), sign in, and try again")


def _reset(text: str) -> str:
    """'resets at 14:00 UTC' from Claude's 'usage limit reached|<epoch>' form, else what the text says."""
    m = re.search(r"\|(\d{9,11})\b", text)
    if m:
        when = datetime.fromtimestamp(int(m.group(1)), tz=UTC)
        return f"; it resets at {when:%Y-%m-%d %H:%M} UTC"
    m = re.search(r"(resets? [^.\n]{1,40}|try again (?:in|at) [^.\n]{1,40})", text, re.IGNORECASE)
    return f" ({m.group(1).strip()})" if m else ""


USAGE = re.compile(r"usage limit|hit your (?:usage )?limit|limit reached|5-hour limit|weekly limit", re.IGNORECASE)
AUTH = re.compile(r"invalid api key|please run /login|/login|oauth token (?:has )?expired|\b401\b|unauthori[sz]ed|"
                  r"authentication[_ ]error|not logged in|incorrect api key|invalid bearer|invalid x-api-key",
                  re.IGNORECASE)
RATE = re.compile(r"\b429\b|rate[_ ]?limit|too many requests", re.IGNORECASE)
CREDIT = re.compile(r"credit balance|insufficient_quota|exceeded your current quota|billing", re.IGNORECASE)
OVERLOADED = re.compile(r"\b529\b|overloaded", re.IGNORECASE)


def classify(engine: str, *, texts: list[str], retries: list[dict[str, Any]], exit_code: int | None,
             route: str) -> EngineFailure | None:
    """The failure behind a run that ended without an answer, or None when nothing says it failed."""
    text = "\n".join(t for t in texts if t)
    vendor = "Anthropic" if engine == "claude-cli" else "OpenAI"
    plan = "Claude plan" if engine == "claude-cli" else "ChatGPT plan's Codex allowance"
    command = BINARIES.get(engine, engine)
    categories = {str(r.get("error") or "") for r in retries}
    statuses = {r.get("error_status") for r in retries}

    if USAGE.search(text):
        return EngineFailure("usage_limit", (
            f"your {plan} usage limit is reached{_reset(text)}. This is your plan's allowance, not a login problem: "
            f"the run works again once the limit resets, or bill an API key instead (`--billing api`)"))
    if 429 in statuses or "rate_limit" in categories or (RATE.search(text) and not AUTH.search(text)):
        return EngineFailure("rate_limit", (
            f"{vendor} is rate-limiting this account (429) and `{command}`'s own retries ran out. This is a rate "
            "limit, not a bad login: wait a minute or two and try again"))
    if "billing_error" in categories or CREDIT.search(text):
        return EngineFailure("billing", (
            f"the {vendor} account behind the API key has no credit left. Add credit "
            + ("at https://console.anthropic.com/settings/billing" if engine == "claude-cli" else
               "at https://platform.openai.com/settings/organization/billing")
            + ", or use your plan instead (`--billing plan`)"))
    if "account_on_hold" in categories:
        return EngineFailure("on_hold", f"{vendor} has put this account on hold; `{command}` cannot run until it is lifted")
    if statuses & {401, 403} or categories & {"authentication_failed", "oauth_org_not_allowed"} or AUTH.search(text):
        if route == "plan-token":
            what = ("the token from `claude setup-token` (CLAUDE_CODE_OAUTH_TOKEN) was refused. Make a new one with "
                    "`claude setup-token` and update the secret")
        elif route == "api":
            what = f"{vendor} rejected the API key. Check the key, or make a new one"
        else:
            what = (f"`{command}` is not signed in, or its sign-in was refused. Run `{command}` and sign in again "
                    + ("(`/login`)" if engine == "claude-cli" else "(`codex login`)"))
        return EngineFailure("auth", f"{what}. This is a login problem (401), not a rate limit")
    if "overloaded" in categories or OVERLOADED.search(text):
        return EngineFailure("overloaded", f"{vendor}'s API is overloaded and the retries ran out. Try again in a few minutes")
    if exit_code not in (0, None) and text.strip():
        first = text.strip().splitlines()[-1][:300]
        return EngineFailure("crashed", f"`{command}` stopped with exit code {exit_code}: {first}")
    return None
