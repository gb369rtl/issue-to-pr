"""The shell MCP server: run one command in the repository, with a time limit.

    python -m issue_to_pr.mcp_servers.shell --root /workspace
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from .common import run_process, trim

MAX_TIMEOUT_S = 600


class CommandResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int


def build_server(root: Path, shell_path: str | None = None) -> MCPServer:
    root = root.resolve()
    shell_path = shell_path or ("/bin/bash" if os.name == "posix" else None)
    server = MCPServer(
        name="shell",
        instructions="Run shell commands in the repository root. There is no network.",
    )

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
    )
    def run(command: str, timeout_s: int = 120) -> CommandResult:
        """Run one shell command in the repository root and return its exit code and output.

        Output is trimmed to its first and last few thousand characters. The
        command is killed after timeout_s seconds (at most 600).
        """
        timeout = max(1, min(timeout_s, MAX_TIMEOUT_S))
        if shell_path:
            done = run_process([shell_path, "-lc", command], cwd=root, timeout_s=timeout)
        else:
            done = run_process(command, cwd=root, timeout_s=timeout, shell=True)
        return CommandResult(
            exit_code=done.exit_code,
            stdout=trim(done.stdout),
            stderr=trim(done.stderr),
            timed_out=done.timed_out,
            duration_ms=done.duration_ms,
        )

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--shell", default=None, help="shell executable, /bin/bash by default on POSIX")
    args = parser.parse_args()
    build_server(args.root, args.shell).run("stdio")


if __name__ == "__main__":
    main()
