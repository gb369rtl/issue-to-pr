"""The run viewer: the sheet's parts from stored rows, and the pages that draw them."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from test_agent_loop import FIX, REPRO, TEST_ID

from issue_to_pr.store import RunStore
from issue_to_pr.viewer.app import create_viewer
from issue_to_pr.viewer.sheet import build_sheet, parse_diff, side_by_side

DIFF = """diff --git a/durations/__init__.py b/durations/__init__.py
index 1..2 100644
--- a/durations/__init__.py
+++ b/durations/__init__.py
@@ -36,4 +36,4 @@ def format_duration(seconds: int) -> str:
         parts.append(f"{minutes}m")
-    if not parts:
+    if secs or not parts:
         parts.append(f"{secs}s")
     return "".join(parts)
"""


def seeded_store(tmp_path, status="resolved"):
    store = RunStore(tmp_path / "runs.sqlite3")
    run_id = store.start_run(repository="demo", issue_number=7, issue_title="format_duration drops the seconds",
                             base_commit="abcdef123456", provider="anthropic", model="claude-opus-5-5")
    steps = [
        ("config", "limits", {"max_usd": 2.0, "max_seconds": 1200, "max_steps_per_attempt": 10, "max_attempts": 3, "effort": "high", "model": "anthropic:claude-opus-5-5"}, None, False),
        ("model", "claude-opus-5-5", None, None, False),
        ("tool", "search_code", {"pattern": "def format_duration"}, "1 hit", False),
        ("tool", "read_file", {"path": "durations/__init__.py"}, "40 lines", False),
        ("tool", "apply_patch", {"patch": REPRO}, "applied", False),
        ("tool", "run_tests", {"selection": [TEST_ID]}, "1 failed", False),
        ("tool", "apply_patch", {"patch": FIX}, "applied", False),
        ("tool", "run_tests", {}, "16 passed", False),
    ]
    for seq, (kind, name, args, summary, err) in enumerate(steps, start=1):
        store.add_step(run_id, seq, 1, kind, name, arguments=args, summary=summary, is_error=err, ms=12.0,
                       cost_usd=0.05 if kind == "model" else None)
    verdict = {"passed": True, "problem": "", "details": {
        "stage": "suite", "reproducing_test": TEST_ID,
        "before": {"failed": [{"nodeid": TEST_ID, "exception": "AssertionError", "message": "assert '1m' == '1m30s'"}]},
        "after": {"passed": [TEST_ID]}, "suite_passed": 16, "baseline_failing": [], "new_failures": [], "flaky": []}}
    store.add_step(run_id, 9, 1, "verify", "submit", arguments={"reproducing_test": TEST_ID}, result=json.dumps(verdict), summary="passed")
    store.finish_run(run_id, status=status, attempts=1, tool_calls=6, cost_usd=0.05, duration_s=42.0,
                     result_json={"diff": DIFF, "files": [{"path": "durations/__init__.py", "added": 1, "removed": 1}]})
    return store, run_id


def test_stages_and_zones(tmp_path):
    store, run_id = seeded_store(tmp_path)
    sheet = build_sheet(store.run(run_id), store.steps(run_id))
    zones = [e.zone for e in sheet["events"]]
    assert zones == ["B1", "B2", "C1", "C2", "D1", "E1", "E2"]
    assert len(set(zones)) == len(zones)
    views = {v.key: v for v in sheet["views"]}
    assert views["reproduce"].evidence == ["test_keeps_seconds_after_minutes", "failed with AssertionError"]
    assert views["pr"].evidence == ["ready for a pull request"] and views["pr"].events == 1
    assert views["patch"].evidence == ["durations/__init__.py +1 −1"]
    assert views["suite"].state == "done" and views["pr"].state == "done"
    assert sheet["certificate"]["before"] == "✕ AssertionError" and sheet["certificate"]["after"] == "✓ passed"
    [rev] = sheet["revisions"]
    assert rev.letter == "A" and rev.passed is True and rev.tool_calls == 6 and rev.cost == 0.05


def test_tool_results_read_as_one_line():
    from issue_to_pr.viewer.sheet import describe_result

    tests = json.dumps({"passed": ["a"], "failed": [{"nodeid": "b", "exception": "AssertionError"}], "collection_errors": []})
    assert describe_result("run_tests", tests, None) == "1 passed, 1 failed: AssertionError"
    hits = json.dumps({"hits": [{"path": "pkg/sub/mod.py", "line": 26, "text": "x"}], "truncated": False})
    assert describe_result("search_code", hits, None) == "1 hit · sub/mod.py:26"
    assert describe_result("read_file", json.dumps({"start_line": 1, "end_line": 40, "total_lines": 90}), None) == "lines 1–40 of 90"
    assert describe_result("run", "not json", "fallback") == "fallback"


def test_limits_flag_near_the_ceiling(tmp_path):
    store, run_id = seeded_store(tmp_path)
    store.finish_run(run_id, cost_usd=1.9)
    limits = {l.label: l for l in build_sheet(store.run(run_id), store.steps(run_id))["limits"]}
    assert limits["Cost"].near and limits["Cost"].text == "$1.90 / $2.00"
    assert not limits["Attempts"].near


def test_diff_parsing_and_pairing():
    lines = parse_diff(DIFF)
    kinds = [l.kind for l in lines]
    assert kinds == ["file", "hunk", "context", "remove", "add", "context", "context"]
    removed = next(l for l in lines if l.kind == "remove")
    assert removed.old == 37 and removed.text == "    if not parts:"
    pairs = side_by_side(lines)
    assert any(l and r and l.kind == "remove" and r.kind == "add" for l, r in pairs)


def test_pages_render(tmp_path):
    store, run_id = seeded_store(tmp_path)
    client = TestClient(create_viewer(tmp_path / "runs.sqlite3"))
    index = client.get("/")
    assert index.status_code == 200 and run_id in index.text and "Drawing register" in index.text
    page = client.get(f"/runs/{run_id}")
    assert page.status_code == 200
    for text in ("Reproduce, view C", 'id="C2"', "Test certificate", "Change sheet", "if secs or not parts:", "Limits used"):
        assert text in page.text, text
    assert client.get("/runs/nope").status_code == 404
    events = client.get(f"/runs/{run_id}/events", params={"after": 5}).json()
    assert [e["zone"] for e in events["events"]] == ["C2", "D1", "E1", "E2"]
    traj = client.get(f"/runs/{run_id}/trajectory.jsonl")
    assert traj.status_code == 200 and traj.text.splitlines()[0].startswith('{"type": "run"')


def test_model_text_is_escaped(tmp_path):
    store, run_id = seeded_store(tmp_path)
    store.finish_run(run_id, status="failed")
    store.add_step(run_id, 10, 1, "tool", "run", arguments={"command": "<script>alert(1)</script>"}, summary="<img src=x onerror=alert(1)>")
    page = TestClient(create_viewer(tmp_path / "runs.sqlite3")).get(f"/runs/{run_id}").text
    assert "<script>alert(1)</script>" not in page and "&lt;img src=x" in page


def test_rejections_read_as_a_few_words_in_the_register():
    from issue_to_pr.viewer.sheet import short_problem

    assert short_problem("The reproducing test t already passes on the unfixed code, so it does not show the bug.") == "test already passes"
    assert short_problem("The diff breaks the runner's rules: lock file changed") == "breaks a diff rule"
    assert short_problem("The fix breaks other tests: a, b") == "new test failures"
    assert short_problem("Something nobody planned for happened in a way that is long") == "Something nobody planned for happened..."


def test_a_trajectory_download_leaves_no_temporary_file(tmp_path, monkeypatch):
    import tempfile

    store, run_id = seeded_store(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    traj = TestClient(create_viewer(tmp_path / "runs.sqlite3")).get(f"/runs/{run_id}/trajectory.jsonl")
    assert traj.status_code == 200 and len(traj.text.splitlines()) == 1 + len(store.steps(run_id))
    assert list(scratch.iterdir()) == []
