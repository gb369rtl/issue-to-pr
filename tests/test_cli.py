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


def test_cli_runs_an_issue_with_a_cli_engine_and_says_how_it_bills_first(demo_repo, tmp_path):
    """`--engine claude-cli` with an API key in the shell: the billing line comes before anything runs."""
    import json
    import os

    from fake_cli import install
    from test_engines import CALLS

    fake = install(tmp_path / "bin") / "claude"
    script = tmp_path / "scenario.json"
    script.write_text(json.dumps({"calls": CALLS, "mode": "ok"}), encoding="utf-8")
    env = {**os.environ, "FAKE_CLI_SCRIPT": str(script), "ANTHROPIC_API_KEY": "sk-ant-test-cli-engine-key"}
    done = subprocess.run(
        [sys.executable, "-m", "issue_to_pr.cli", "run", "--repo", str(demo_repo), "--issue-file",
         str(demo_repo / "ISSUE.md"), "--issue-number", "7", "--engine", "claude-cli", "--cli-path", str(fake),
         "--sandbox", "local", "--db", str(tmp_path / "runs.sqlite3")],
        capture_output=True, text=True, timeout=300, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    billing = done.stdout.index("Billing: This run bills your Anthropic API account, per token, not your Claude plan.")
    assert billing < done.stdout.index("verify  attempt 1: passed") < done.stdout.index("Status: resolved")
    assert "sk-ant-test-cli-engine-key" not in done.stdout + done.stderr
