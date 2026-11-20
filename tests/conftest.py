from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest
from mcp import Client

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo-repo"
GIT_ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *GIT_ID, *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def demo_repo(tmp_path: Path) -> Path:
    """A fresh git repository holding the demo project with its seeded bug."""
    root = tmp_path / "repo"
    shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    return root


def call(server, tool: str, arguments: dict | None = None):
    """Call one tool on an in-process MCP server and return the result."""

    async def go():
        async with Client(server) as client:
            return await client.call_tool(tool, arguments or {})

    return asyncio.run(go())
