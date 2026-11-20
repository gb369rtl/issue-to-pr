"""The command line runs one issue end to end and prints the diff."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "demo-script.json"


def test_cli_fixes_the_demo_issue_offline(demo_repo, tmp_path):
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "issue_to_pr.cli",
            "run",
            "--repo",
            str(demo_repo),
            "--issue-file",
            str(demo_repo / "ISSUE.md"),
            "--model",
            f"scripted:{SCRIPT}",
            "--sandbox",
            "local",
            "--db",
            str(tmp_path / "runs.sqlite3"),
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Status: resolved" in done.stdout
    assert "+    if secs or not parts:" in done.stdout
    assert "verify  attempt 1: passed" in done.stdout
