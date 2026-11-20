"""Stage 1 is done when a script can search, patch and run tests through MCP alone."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mcp_smoke.py"


def test_smoke_script_over_stdio(demo_repo):
    done = subprocess.run(
        [sys.executable, str(SCRIPT), str(demo_repo)], capture_output=True, text=True, timeout=180
    )
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["search_hits"] == ["durations/__init__.py:37"]
    assert report["reproducing_test_added"] is True
    assert report["before_fix"] == {
        "failed": ["tests/test_issue_seconds.py::test_keeps_seconds_after_minutes"],
        "exception": "AssertionError",
    }
    assert report["fix_applied"] is True
    assert report["after_fix"] == {"passed": 16, "failed": 0}
    assert sorted(report["changed_files"]) == ["durations/__init__.py", "tests/test_issue_seconds.py"]
