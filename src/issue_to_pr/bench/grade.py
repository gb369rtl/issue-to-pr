"""Grade predictions with SWE-rebench's own Docker harness, then read its report.

The harness is a fork of SWE-bench (https://github.com/SWE-rebench/SWE-bench-fork).
Install it in its own environment, since it pins its own dependencies:

    uv venv .harness && uv pip install --python .harness git+https://github.com/SWE-rebench/SWE-bench-fork

A task counts as resolved only if its FAIL_TO_PASS tests now pass and its
PASS_TO_PASS tests still pass. The agent never saw those tests.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GradeReport:
    resolved: set[str]
    unresolved: set[str]
    errors: set[str]
    empty: set[str]

    @classmethod
    def from_file(cls, path: Path) -> GradeReport:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            resolved=set(data.get("resolved_ids", [])),
            unresolved=set(data.get("unresolved_ids", [])),
            errors=set(data.get("error_ids", [])),
            empty=set(data.get("empty_patch_ids", [])),
        )


def grade(
    run_dir: Path,
    *,
    harness_python: str,
    dataset: str = "nebius/SWE-rebench-leaderboard",
    split: str | None = None,
    namespace: str = "swerebench",
    run_id: str = "issue-to-pr",
    workers: int = 1,
) -> Path:
    """Run the harness on run_dir/predictions.jsonl and return the path of its summary report."""
    preds = run_dir / "predictions.jsonl"
    ids = [json.loads(l)["instance_id"] for l in preds.read_text(encoding="utf-8").splitlines() if l.strip()]
    cmd = [
        harness_python, "-m", "swebench.harness.run_evaluation",
        "--dataset_name", dataset,
        "--predictions_path", str(preds.resolve()),
        "--run_id", run_id,
        "--namespace", namespace,
        "--cache_level", "base",
        "--clean", "True",
        "--max_workers", str(workers),
        "--instance_ids", *ids,
    ]
    if split:
        cmd += ["--split", split]
    subprocess.run(cmd, cwd=run_dir, check=True)
    model = json.loads(preds.read_text(encoding="utf-8").splitlines()[0])["model_name_or_path"]
    report = run_dir / f"{model.replace('/', '__')}.{run_id}.json"
    if not report.exists():
        found = sorted(run_dir.glob(f"*.{run_id}.json"))
        if not found:
            raise FileNotFoundError(f"no harness report for run {run_id} in {run_dir}")
        report = found[-1]
    return report
