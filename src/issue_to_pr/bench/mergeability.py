"""Measuring mergeability, not only "the tests pass": a blinded review sample, METR's method.

Roughly half of the agent pull requests that pass a benchmark's tests would not
be merged by the project's maintainers (METR, 2026-03-10). A resolve rate
cannot show that, so the benchmark also produces a sample for people to judge:

    issue-to-pr bench review-sample --predictions A.jsonl --predictions B.jsonl \\
        --tasks bench/tasks/sample.jsonl --n 20 --out bench/review
    # reviewers fill in bench/review/sheet.csv, reading only bench/review/items/
    issue-to-pr bench review-score --review bench/review

Patches from every source are drawn, shuffled and numbered together. The items
and the answer sheet carry no source, model or agent name; key.json holds that
and is read only when scoring.
"""

from __future__ import annotations

import csv
import json
import random
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .stats import percent, wilson
from .tasks import Task

VERDICTS = ("merge", "merge-after-changes", "reject")
SHEET_COLUMNS = ["item", "instance_id", "verdict", "minutes", "notes"]


@dataclass(frozen=True)
class Candidate:
    source: str
    instance_id: str
    patch: str


def load_predictions(path: Path) -> tuple[str, list[Candidate]]:
    """A SWE-bench predictions file: its source label (the file's model name) and its non-empty patches."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    label = next((r.get("model_name_or_path") for r in rows if r.get("model_name_or_path")), path.stem)
    return label, [Candidate(label, r["instance_id"], r["model_patch"]) for r in rows if (r.get("model_patch") or "").strip()]


def _item_text(item: str, task: Task | None, instance_id: str, patch: str) -> str:
    fence = "````"  # longer than any fence a patch or an issue is likely to hold
    lines = [f"# Review item {item}", "", f"Repository: {task.repo if task else '?'}  ", f"Task: {instance_id}  "]
    if task is not None:
        lines += [f"Base commit: {task.base_commit}", "", "## The issue", "", fence + "text", task.problem_statement.strip(), fence]
    lines += ["", "## The change", "", fence + "diff", patch.rstrip("\n"), fence, "",
              "Would you merge this as it is, merge it after changes, or reject it? Record it in sheet.csv.", ""]
    return "\n".join(lines)


def make_sample(predictions: list[Path], tasks: list[Task], n: int, out: Path, seed: int = 2026) -> dict[str, str]:
    """Draw up to `n` patches from each predictions file, shuffle them together, write the items, sheet and key."""
    rng = random.Random(seed)
    by_id = {t.instance_id: t for t in tasks}
    drawn: list[Candidate] = []
    labels: list[str] = []
    for path in predictions:
        label, candidates = load_predictions(path)
        if label in labels:
            label = f"{label} ({path.name})"
            candidates = [Candidate(label, c.instance_id, c.patch) for c in candidates]
        labels.append(label)
        candidates = sorted(candidates, key=lambda c: c.instance_id)
        drawn += rng.sample(candidates, min(n, len(candidates)))
    rng.shuffle(drawn)
    (out / "items").mkdir(parents=True, exist_ok=True)
    key: dict[str, str] = {}
    width = max(2, len(str(len(drawn))))
    with (out / "sheet.csv").open("w", encoding="utf-8", newline="") as fh:
        sheet = csv.writer(fh)
        sheet.writerow(SHEET_COLUMNS)
        for i, cand in enumerate(drawn, start=1):
            item = f"R{i:0{width}d}"
            key[item] = cand.source
            (out / "items" / f"{item}.md").write_text(_item_text(item, by_id.get(cand.instance_id), cand.instance_id, cand.patch),
                                                      encoding="utf-8")
            sheet.writerow([item, cand.instance_id, "", "", ""])
    (out / "key.json").write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")
    return key


@dataclass
class SourceScore:
    source: str
    reviewed: int
    verdicts: Counter
    minutes: list[float]

    @property
    def merge_rate(self) -> float:
        return self.verdicts["merge"] / self.reviewed if self.reviewed else 0.0


def score(review: Path) -> tuple[list[SourceScore], str]:
    """Unblind a filled sheet: per source, how many items reviewers would merge as they are."""
    key = json.loads((review / "key.json").read_text(encoding="utf-8"))
    with (review / "sheet.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    scores: dict[str, SourceScore] = {}
    problems = []
    for row in rows:
        verdict = (row.get("verdict") or "").strip().lower()
        if not verdict:
            continue
        if verdict not in VERDICTS:
            problems.append(f"{row['item']}: verdict {verdict!r} is not one of {', '.join(VERDICTS)}")
            continue
        source = key[row["item"]]
        s = scores.setdefault(source, SourceScore(source, 0, Counter(), []))
        s.reviewed += 1
        s.verdicts[verdict] += 1
        try:
            s.minutes.append(float(row.get("minutes") or ""))
        except ValueError:
            pass
    if problems:
        raise ValueError("; ".join(problems))
    lines = ["| Source | Reviewed | Merge as is | After changes | Reject | Mean review minutes |", "|---|---:|---:|---:|---:|---:|"]
    for s in sorted(scores.values(), key=lambda x: x.source):
        low, high = wilson(s.verdicts["merge"], s.reviewed)
        minutes = f"{sum(s.minutes) / len(s.minutes):.1f}" if s.minutes else "not recorded"
        lines.append(f"| {s.source} | {s.reviewed} | {s.verdicts['merge']} = {percent(s.merge_rate)} "
                     f"(95% CI {percent(low)}–{percent(high)}) | {s.verdicts['merge-after-changes']} | "
                     f"{s.verdicts['reject']} | {minutes} |")
    return list(scores.values()), "\n".join(lines)
