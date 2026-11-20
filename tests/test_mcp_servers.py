"""Each MCP server, called in-process through a real MCP client."""

from __future__ import annotations

import sys

from conftest import call, git

from issue_to_pr.mcp_servers import repo, shell, testrunner
from issue_to_pr.mcp_servers.testrunner import exception_type

FIX = """\
--- a/durations/__init__.py
+++ b/durations/__init__.py
@@ -34,6 +34,6 @@ def format_duration(seconds: int) -> str:
         parts.append(f"{hours}h")
     if minutes:
         parts.append(f"{minutes}m")
-    if not parts:
+    if secs or not parts:
         parts.append(f"{secs}s")
     return "".join(parts)
"""


def test_repo_lists_tools_with_read_only_hints(demo_repo):
    import asyncio

    from mcp import Client

    async def go():
        async with Client(repo.build_server(demo_repo)) as client:
            return await client.list_tools()

    tools = {t.name: t for t in asyncio.run(go()).tools}
    assert set(tools) == {"search_code", "read_file", "list_dir", "apply_patch", "diff"}
    assert tools["search_code"].annotations.read_only_hint is True
    assert tools["apply_patch"].annotations.read_only_hint is False
    assert tools["diff"].output_schema is not None


def test_search_read_and_list(demo_repo):
    server = repo.build_server(demo_repo)
    found = call(server, "search_code", {"pattern": "def format_duration"}).structured_content
    assert found["hits"] == [{"path": "durations/__init__.py", "line": 26, "text": "def format_duration(seconds: int) -> str:"}]

    view = call(server, "read_file", {"path": "durations/__init__.py", "start_line": 36, "end_line": 39}).structured_content
    assert view["start_line"] == 36 and view["total_lines"] == 39
    assert "37 |     if not parts:" in view["content"]

    assert call(server, "list_dir", {}).structured_content["result"] == [
        "ISSUE.md",
        "conftest.py",
        "durations/",
        "pyproject.toml",
        "tests/",
    ]


def test_paths_cannot_leave_the_repo_or_enter_git(demo_repo):
    server = repo.build_server(demo_repo)
    for path in ("../outside.txt", "/etc/passwd", ".git/config"):
        result = call(server, "read_file", {"path": path})
        assert result.is_error, path


def test_apply_patch_checks_before_applying(demo_repo):
    server = repo.build_server(demo_repo)
    bad = FIX.replace("if not parts:", "if nothing_like_this:")
    result = call(server, "apply_patch", {"patch": bad}).structured_content
    assert result["applied"] is False and result["error"]
    assert git(demo_repo, "status", "--porcelain") == ""  # nothing changed

    result = call(server, "apply_patch", {"patch": FIX}).structured_content
    assert result == {"applied": True, "files": ["durations/__init__.py"], "error": None}

    d = call(server, "diff", {}).structured_content
    assert d["files"] == [{"path": "durations/__init__.py", "added": 1, "removed": 1}]
    assert "+    if secs or not parts:" in d["diff"]


def test_patch_touching_git_dir_is_refused(demo_repo):
    patch = "--- a/.git/hooks/pre-commit\n+++ b/.git/hooks/pre-commit\n@@ -0,0 +1 @@\n+echo hi\n"
    result = call(repo.build_server(demo_repo), "apply_patch", {"patch": patch}).structured_content
    assert result["applied"] is False and ".git" in result["error"]


def test_diff_includes_new_files(demo_repo):
    (demo_repo / "tests" / "test_new.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    d = call(repo.build_server(demo_repo), "diff", {}).structured_content
    assert {"path": "tests/test_new.py", "added": 2, "removed": 0} in d["files"]


def test_shell_runs_with_a_time_limit(demo_repo):
    server = shell.build_server(demo_repo)
    ok = call(server, "run", {"command": f'"{sys.executable}" -c "print(6*7)"'}).structured_content
    assert ok["exit_code"] == 0 and ok["stdout"].strip() == "42"
    slow = call(server, "run", {"command": f'"{sys.executable}" -c "import time; time.sleep(30)"', "timeout_s": 1})
    assert slow.structured_content["timed_out"] is True


def test_tests_server_reports_structured_results(demo_repo):
    server = testrunner.build_server(demo_repo, [sys.executable, "-m", "pytest"])
    listed = call(server, "list_tests", {}).structured_content
    assert listed["count"] == 15
    assert "tests/test_durations.py::test_format_rejects_negative" in listed["tests"]

    run = call(server, "run_tests", {}).structured_content
    assert run["exit_code"] == 0 and len(run["passed"]) == 15 and run["failed"] == []

    (demo_repo / "tests" / "test_issue.py").write_text(
        "from durations import format_duration\n\n"
        "def test_keeps_seconds():\n    assert format_duration(90) == '1m30s'\n\n"
        "def test_broken_import():\n    import no_such_module\n",
        encoding="utf-8",
    )
    run = call(server, "run_tests", {"selection": ["tests/test_issue.py"]}).structured_content
    failures = {f["nodeid"]: f for f in run["failed"]}
    assert failures["tests/test_issue.py::test_keeps_seconds"]["exception"] == "AssertionError"
    assert failures["tests/test_issue.py::test_broken_import"]["exception"] == "ModuleNotFoundError"
    assert failures["tests/test_issue.py::test_keeps_seconds"]["phase"] == "call"


def test_collection_errors_are_reported(demo_repo):
    (demo_repo / "tests" / "test_syntax.py").write_text("def broken(:\n", encoding="utf-8")
    server = testrunner.build_server(demo_repo, [sys.executable, "-m", "pytest"])
    run = call(server, "run_tests", {"selection": ["tests/test_syntax.py"]}).structured_content
    assert run["collection_errors"] and run["collection_errors"][0]["phase"] == "collect"


def test_exception_type_parsing():
    assert exception_type("assert 1 == 2") == "AssertionError"
    assert exception_type("AssertionError: boom") == "AssertionError"
    assert exception_type("ModuleNotFoundError: No module named 'x'") == "ModuleNotFoundError"
    assert exception_type("requests.exceptions.ConnectionError: refused") == "ConnectionError"
    assert exception_type("Failed: DID NOT RAISE <class 'ValueError'>") == "Failed"
    assert exception_type(None) is None
