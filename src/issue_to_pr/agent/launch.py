"""Where the three MCP servers run: on this machine, or inside the sandbox."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mcp import StdioServerParameters

SERVERS = ("repo", "shell", "testrunner")


class Launcher(Protocol):
    def params(self, server: str) -> StdioServerParameters: ...


@dataclass(frozen=True)
class LocalLauncher:
    """Runs the servers as local subprocesses. For development and tests only: no isolation."""

    root: Path
    test_cmd: str = f'"{sys.executable}" -m pytest'
    python: str = sys.executable

    def params(self, server: str) -> StdioServerParameters:
        args = ["-m", f"issue_to_pr.mcp_servers.{server}", "--root", str(self.root)]
        if server == "testrunner":
            args += ["--test-cmd", self.test_cmd]
        return StdioServerParameters(command=self.python, args=args)
