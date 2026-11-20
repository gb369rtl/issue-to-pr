"""Benchmark tasks: fetch them, keep them as JSON Lines, and draw a fixed sample.

Tasks come from SWE-rebench (https://huggingface.co/datasets/nebius/SWE-rebench-leaderboard),
which adds fresh tasks from real repositories every month. Taking tasks created
after the model's training cutoff keeps the score free of memorised fixes.
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

ROWS_API = "https://datasets-server.huggingface.co/rows"
SPLITS_API = "https://datasets-server.huggingface.co/splits"
DEFAULT_DATASET = "nebius/SWE-rebench-leaderboard"


def _json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str) and value.strip():
        return [str(v) for v in json.loads(value)]
    return []


@dataclass(frozen=True)
class Task:
    instance_id: str
    repo: str
    base_commit: str
    problem_statement: str
    created_at: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    gold_files: list[str]
    image: str | None
    test_cmd: str | None
    split: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: dict[str, Any], split: str = "") -> Task:
        install = row.get("install_config") or {}
        if isinstance(install, str):
            install = json.loads(install) if install.strip() else {}
        image = row.get("docker_image") or row.get("image_name")
        return cls(
            instance_id=row["instance_id"],
            repo=row["repo"],
            base_commit=row["base_commit"],
            problem_statement=row.get("problem_statement") or "",
            created_at=str(row.get("created_at") or ""),
            fail_to_pass=_json_list(row.get("FAIL_TO_PASS")),
            pass_to_pass=_json_list(row.get("PASS_TO_PASS")),
            gold_files=sorted(_files_in_patch(row.get("patch") or "")),
            image=image,
            test_cmd=install.get("test_cmd") if isinstance(install, dict) else None,
            split=split,
        )

    @property
    def title(self) -> str:
        first = self.problem_statement.strip().splitlines()[0] if self.problem_statement.strip() else self.instance_id
        return first.lstrip("# ").strip()[:200]


def _files_in_patch(patch: str) -> set[str]:
    return {line[6:].strip() for line in patch.splitlines() if line.startswith("+++ b/")}


def fetch_split(dataset: str, split: str, config: str = "default", page: int = 100, client: httpx.Client | None = None) -> list[Task]:
    """Download a whole split through the Hugging Face datasets-server API (no key needed for public data)."""
    own = client is None
    client = client or httpx.Client(timeout=60.0)
    tasks: list[Task] = []
    try:
        offset = 0
        while True:
            resp = client.get(ROWS_API, params={"dataset": dataset, "config": config, "split": split, "offset": offset, "length": page})
            resp.raise_for_status()
            data = resp.json()
            rows = data.get("rows", [])
            tasks += [Task.from_row(r["row"], split) for r in rows]
            offset += len(rows)
            if not rows or offset >= data.get("num_rows_total", 0):
                return tasks
    finally:
        if own:
            client.close()


def list_splits(dataset: str, client: httpx.Client | None = None) -> list[str]:
    own = client is None
    client = client or httpx.Client(timeout=60.0)
    try:
        resp = client.get(SPLITS_API, params={"dataset": dataset})
        resp.raise_for_status()
        return [s["split"] for s in resp.json().get("splits", [])]
    finally:
        if own:
            client.close()


def save(tasks: list[Task], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for t in tasks:
            fh.write(json.dumps(asdict(t)) + "\n")


def load(path: Path) -> list[Task]:
    return [Task(**json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def select(tasks: list[Task], n: int, *, created_after: str = "", seed: int = 2026, per_repo: int = 3) -> list[Task]:
    """A fixed, spread-out sample: newer than the cutoff, with an image, at most `per_repo` per repository.

    Repositories are taken round-robin in a seeded random order, so one large
    project cannot dominate the score, and the same seed always gives the same tasks.
    """
    eligible = [t for t in tasks if t.image and t.fail_to_pass and t.created_at >= created_after]
    by_repo: dict[str, list[Task]] = defaultdict(list)
    for t in sorted(eligible, key=lambda t: t.instance_id):
        by_repo[t.repo].append(t)
    rng = random.Random(seed)
    for group in by_repo.values():
        rng.shuffle(group)
    repos = sorted(by_repo)
    rng.shuffle(repos)
    chosen: list[Task] = []
    for round_ in range(per_repo):
        for repo in repos:
            if len(chosen) == n:
                return chosen
            if round_ < len(by_repo[repo]):
                chosen.append(by_repo[repo][round_])
    return chosen
