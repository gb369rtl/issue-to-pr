"""Stage 1 check: search, patch and test a repository through MCP alone.

Launches the repo, shell and tests servers as subprocesses over stdio, exactly
as the agent will reach them, and uses nothing but MCP tool calls.

    uv run python scripts/mcp_smoke.py <path to a git repository of examples/demo-repo>
"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from mcp import Client, StdioServerParameters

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

REPRO_TEST = """\
--- /dev/null
+++ b/tests/test_issue_seconds.py
@@ -0,0 +1,5 @@
+from durations import format_duration
+
+
+def test_keeps_seconds_after_minutes():
+    assert format_duration(90) == "1m30s"
"""


def server(module: str, root: Path, *extra: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", f"issue_to_pr.mcp_servers.{module}", "--root", str(root), *extra],
    )


async def main(root: Path) -> dict:
    async with AsyncExitStack() as stack:
        repo = await stack.enter_async_context(Client(server("repo", root)))
        shell = await stack.enter_async_context(Client(server("shell", root)))
        tests = await stack.enter_async_context(
            Client(server("testrunner", root, "--test-cmd", f'"{sys.executable}" -m pytest'))
        )

        found = (await repo.call_tool("search_code", {"pattern": "if not parts"})).structured_content
        added = (await repo.call_tool("apply_patch", {"patch": REPRO_TEST})).structured_content
        before = (await tests.call_tool("run_tests", {"selection": ["tests/test_issue_seconds.py"]})).structured_content
        fixed = (await repo.call_tool("apply_patch", {"patch": FIX})).structured_content
        after = (await tests.call_tool("run_tests", {})).structured_content
        diff = (await repo.call_tool("diff", {})).structured_content
        status = (await shell.call_tool("run", {"command": "git status --short"})).structured_content

    return {
        "search_hits": [f'{h["path"]}:{h["line"]}' for h in found["hits"]],
        "reproducing_test_added": added["applied"],
        "before_fix": {"failed": [f["nodeid"] for f in before["failed"]], "exception": before["failed"][0]["exception"]},
        "fix_applied": fixed["applied"],
        "after_fix": {"passed": len(after["passed"]), "failed": len(after["failed"])},
        "changed_files": [f["path"] for f in diff["files"]],
        "git_status": status["stdout"].split(),
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(json.dumps(asyncio.run(main(Path(sys.argv[1]).resolve())), indent=2))
