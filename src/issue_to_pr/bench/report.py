"""Turn run records and the harness report into the numbers RESULTS.md publishes."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .grade import GradeReport
from .run import TaskRecord
from .stats import mcnemar_exact, median_or_none, percent, wilson


def load_records(run_dir: Path) -> list[TaskRecord]:
    lines = (run_dir / "records.jsonl").read_text(encoding="utf-8").splitlines()
    return [TaskRecord(**json.loads(l)) for l in lines if l.strip()]


def failure_reason(rec: TaskRecord, resolved: bool) -> str:
    """The design's four failure kinds, plus the honest extra: verified by the runner but wrong."""
    if resolved:
        return "resolved"
    if rec.status in ("error", "setup_failed"):
        return "infrastructure error"
    if rec.status == "out_of_budget":
        return "out of budget"
    if rec.verified:
        return "passed the runner's check, failed the hidden tests"
    if not rec.localized:
        return "could not locate"
    if rec.failure_stage in ("suite",):
        return "broke other tests"
    return "wrong fix"


@dataclass
class Summary:
    rows: dict[str, Any]
    reasons: Counter
    markdown: str


def summarize(records: list[TaskRecord], grade: GradeReport, baseline: GradeReport | None = None, label: str = "issue-to-pr") -> Summary:
    n = len(records)
    resolved = [r for r in records if r.instance_id in grade.resolved]
    low, high = wilson(len(resolved), n)
    known_costs = [r.cost_usd for r in records if r.cost_usd is not None]
    total_cost = sum(known_costs) if len(known_costs) == n else None
    reasons = Counter(failure_reason(r, r.instance_id in grade.resolved) for r in records)
    attempts = Counter(r.attempts for r in records if r.instance_id in grade.resolved)
    localized = sum(r.localized for r in records)
    verified = [r for r in records if r.verified]
    verified_wrong = sum(1 for r in verified if r.instance_id not in grade.resolved)
    # Does holding test-changing patches for review catch wrong fixes? Compare the hidden-test failure rate of the two groups.
    held = [r for r in verified if r.needs_review]
    held_wrong = sum(1 for r in held if r.instance_id not in grade.resolved)

    rows: dict[str, Any] = {
        "tasks": n,
        "resolved": len(resolved),
        "resolve_rate": len(resolved) / n if n else 0.0,
        "resolve_rate_ci95": [low, high],
        "verified_by_runner": len(verified),
        "verified_but_wrong": verified_wrong,
        "verified_held_for_review": len(held),
        "held_for_review_but_wrong": held_wrong,
        "not_held_but_wrong": verified_wrong - held_wrong,
        "cost_total_usd": total_cost,
        "cost_per_attempted_usd": total_cost / n if total_cost is not None and n else None,
        "cost_per_resolved_usd": total_cost / len(resolved) if total_cost is not None and resolved else None,
        "median_minutes": (m / 60 if (m := median_or_none([r.duration_s for r in records])) is not None else None),
        "attempts_of_resolved": dict(sorted(attempts.items())),
        "localization_rate": localized / n if n else 0.0,
        "model": records[0].model if records else "",
        "gate": records[0].gate if records else True,
    }

    lines = [
        f"| {label} | |",
        "|---|---|",
        f"| Tasks | {n} |",
        f"| Resolved (hidden tests) | {len(resolved)} = {percent(rows['resolve_rate'])} (95% CI {percent(low)}–{percent(high)}) |",
        f"| Verified by the runner | {len(verified)}, of which {verified_wrong} failed the hidden tests |",
        f"| Verified but held for review (existing tests changed) | {len(held)}, of which {held_wrong} failed the hidden tests |",
        f"| Cost per resolved issue | {'$%.2f' % rows['cost_per_resolved_usd'] if rows['cost_per_resolved_usd'] is not None else 'not known'} |",
        f"| Cost per attempted issue | {'$%.2f' % rows['cost_per_attempted_usd'] if rows['cost_per_attempted_usd'] is not None else 'not known'} |",
        f"| Median time per run | {'%.1f min' % rows['median_minutes'] if rows['median_minutes'] is not None else 'n/a'} |",
        f"| Attempts used (resolved) | {', '.join(f'{k}: {v}' for k, v in rows['attempts_of_resolved'].items()) or 'none'} |",
        f"| Edited a file the real fix edited | {localized} of {n} |",
    ]
    lines += ["", "| Why runs did not resolve | Count |", "|---|---|"]
    lines += [f"| {reason} | {count} |" for reason, count in reasons.most_common() if reason != "resolved"]

    if baseline is not None:
        ours = {r.instance_id for r in resolved}
        theirs = baseline.resolved & {r.instance_id for r in records}
        both, only_us, only_them = len(ours & theirs), len(ours - theirs), len(theirs - ours)
        neither = n - both - only_us - only_them
        p = mcnemar_exact(only_us, only_them)
        rows["paired"] = {"both": both, "only_ours": only_us, "only_baseline": only_them, "neither": neither, "mcnemar_p": p}
        lines += [
            "",
            "| Paired with the baseline | Baseline resolved | Baseline did not |",
            "|---|---|---|",
            f"| {label} resolved | {both} | {only_us} |",
            f"| {label} did not | {only_them} | {neither} |",
            "",
            f"Exact McNemar test on the {only_us + only_them} tasks where they differ: p = {p:.3f}.",
        ]
    return Summary(rows, reasons, "\n".join(lines))
