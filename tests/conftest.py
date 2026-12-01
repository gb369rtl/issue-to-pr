from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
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


@pytest.fixture(autouse=True)
def no_real_agent_cli(tmp_path_factory, monkeypatch):
    """Put `claude` and `codex` stand-ins that refuse to run first on PATH, for every test.

    The machine these tests run on may have the real CLIs installed and signed in to an account
    that is not for tests. A test that needs a CLI passes the fake's path explicitly
    (tests/fake_cli.py); anything that looks one up on PATH finds these and fails loudly.
    """
    guard = tmp_path_factory.getbasetemp() / "no-real-cli"
    if not guard.exists():
        guard.mkdir()
        for name in ("claude", "codex"):
            path = guard / name
            path.write_text(f"#!{sys.executable}\nimport sys\nprint('tests must not run the real {name}', "
                            f"file=sys.stderr)\nsys.exit(97)\n", encoding="utf-8")
            path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{guard}{os.pathsep}{os.environ.get('PATH', '')}")
