"""What runs have cost this month, and how many plan runs today: the cost and plan-usage guard.

Why: a per-run cap does not stop a busy month. Claude Code's own `--max-budget-usd` "can pass the
cap" (it overshot about 8x in one test: linuxjedi.co.uk, 2026-04-18), Copilot users reported bill
shock after the move to usage billing, and Anthropic's plan limits "assume ordinary, individual
usage" (automated loops have led to bans: anthropics/claude-code-action#641). So, besides the cap
per run:

- API billing: a monthly dollar cap. A run does not start once the month is spent, and its own cap
  is lowered to what is left.
- Plan billing (a CLI engine on a Claude or ChatGPT plan): a cap on runs a day, since a plan is not
  billed in dollars.

Where the ledger lives:

- In the GitHub Action, in the repository itself: each run's end comment carries a hidden marker
  (`<!-- issue-to-pr:run {...} -->`) with its engine, billing and cost, and the guard reads the
  markers in comments written by the workflow's own bot this month. It needs no storage, no cache
  and no extra permission, a person can audit it, and a marker in anyone else's comment is ignored.
  Runs in flight at the same moment do not see each other: the cap has a margin of those runs.
- In watch mode, a JSON file beside the state file, shared by every repository watched on the
  machine (it is one person's money and one person's plan).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

MARKER = re.compile(r"<!-- issue-to-pr:run (\{[^\n]*?\}) -->")
KEEP_DAYS = 62
PLAN_RULE = ("Anthropic: advertised plan limits \"assume ordinary, individual usage\" "
             "(https://code.claude.com/docs/en/legal-and-compliance)")


@dataclass(frozen=True)
class Entry:
    at: str  # ISO 8601, UTC
    repository: str
    issue: int
    engine: str
    billing: str  # "api" or "plan"
    usd: float | None  # dollars on an API key; None on a plan


def marker(entry: Entry) -> str:
    """A run's record, as an HTML comment GitHub does not show."""
    return f"<!-- issue-to-pr:run {json.dumps(asdict(entry), separators=(',', ':'))} -->"


def parse_markers(text: str) -> list[Entry]:
    out = []
    for m in MARKER.finditer(text or ""):
        try:
            data = json.loads(m.group(1))
            usd = data.get("usd")
            out.append(Entry(str(data["at"]), str(data.get("repository") or ""), int(data.get("issue") or 0),
                             str(data.get("engine") or ""), str(data.get("billing") or ""),
                             float(usd) if isinstance(usd, (int, float)) else None))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            continue
    return out


def _when(at: str) -> datetime:
    return datetime.fromisoformat(at.replace("Z", "+00:00"))


def month_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_month(now: datetime) -> datetime:
    start = month_start(now)
    return (start + timedelta(days=32)).replace(day=1)


class Ledger(Protocol):
    def entries(self, since: datetime) -> list[Entry]: ...
    def record(self, entry: Entry) -> None: ...


class CommentLedger:
    """The markers in issue comments written by the workflow's bot, since a date (GitHub's issue-comment listing)."""

    def __init__(self, gh: Any, bot_login: str, max_pages: int = 10) -> None:
        self.gh, self.bot_login, self.max_pages = gh, bot_login.lower(), max_pages

    def entries(self, since: datetime) -> list[Entry]:
        found: list[Entry] = []
        stamp = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for page in range(1, self.max_pages + 1):
            batch = self.gh._call("GET", f"{self.gh.base}/issues/comments",
                                  params={"since": stamp, "per_page": 100, "page": page}) or []
            for comment in batch:
                if ((comment.get("user") or {}).get("login") or "").lower() == self.bot_login:
                    found += [e for e in parse_markers(comment.get("body") or "") if _when(e.at) >= since]
            if len(batch) < 100:
                break
        return found

    def record(self, entry: Entry) -> None:
        """Nothing to do: the run's end comment carries its marker."""


class FileLedger:
    """A JSON file on the machine running `issue-to-pr watch`; old entries are dropped after two months."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> list[Entry]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        out = []
        for e in data.get("entries") or []:
            try:
                out.append(Entry(**e))
            except TypeError:
                continue
        return out

    def entries(self, since: datetime) -> list[Entry]:
        return [e for e in self._load() if _when(e.at) >= since]

    def record(self, entry: Entry) -> None:
        cutoff = datetime.now(UTC) - timedelta(days=KEEP_DAYS)
        kept = [e for e in self._load() if _when(e.at) >= cutoff] + [entry]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".ledger-", dir=self.path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"entries": [asdict(e) for e in kept]}, fh, indent=1)
            fh.write("\n")
        os.replace(tmp, self.path)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    per_run_usd: float
    why: str = ""  # when not allowed: a sentence for the issue
    summary: str = ""  # when allowed: a line for the start comment


@dataclass(frozen=True)
class Guard:
    max_usd_month: float | None  # API billing; None: no monthly cap
    max_plan_runs_day: int | None  # plan billing; None or 0: no daily cap
    month_setting: str = "max-usd-per-month"
    day_setting: str = "max-runs-per-day"

    def spent_this_month(self, entries: list[Entry], now: datetime) -> float:
        start = month_start(now)
        return sum(e.usd or 0.0 for e in entries if e.billing == "api" and _when(e.at) >= start)

    def plan_runs_today(self, entries: list[Entry], now: datetime) -> int:
        day = now.astimezone(UTC).date()
        return sum(1 for e in entries if e.billing == "plan" and _when(e.at).date() == day)

    def check(self, entries: list[Entry], *, billing: str, per_run_usd: float, now: datetime) -> Decision:
        if billing == "plan":
            if not self.max_plan_runs_day:
                return Decision(True, per_run_usd)
            runs = self.plan_runs_today(entries, now)
            if runs >= self.max_plan_runs_day:
                return Decision(False, per_run_usd, why=(
                    f"the daily cap for runs on a plan is reached: {runs} plan runs today (UTC), of "
                    f"{self.max_plan_runs_day} allowed (`{self.day_setting}`). It keeps your plan for your own work "
                    f"and its use ordinary; {PLAN_RULE}. It resets at midnight UTC"))
            return Decision(True, per_run_usd, summary=(
                f"run {runs + 1} of {self.max_plan_runs_day} on your plan today (UTC)"))
        if self.max_usd_month is None:
            return Decision(True, per_run_usd)
        spent = self.spent_this_month(entries, now)
        left = self.max_usd_month - spent
        since = month_start(now).strftime("%Y-%m-%d")
        if left <= 0.0001:
            return Decision(False, per_run_usd, why=(
                f"the monthly cap of ${self.max_usd_month:.2f} is reached: ${spent:.2f} spent this month (since "
                f"{since}, UTC). It resets on {next_month(now):%Y-%m-%d}; raise `{self.month_setting}` to allow more"))
        cap = min(per_run_usd, left)
        summary = f"${spent:.2f} of ${self.max_usd_month:.2f} spent this month"
        if cap < per_run_usd:
            summary += f", so this run's cap is ${cap:.2f}"
        return Decision(True, cap, summary=summary)
