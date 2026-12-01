"""The MCP server a CLI engine starts: a relay to the runner's hub, and nothing else.

    python -m issue_to_pr.engines.gateway        (ITP_HUB=127.0.0.1:<port>, ITP_HUB_TOKEN=<per-run token>)

The CLI (claude or codex) is the MCP client and starts this over stdio, as its only server. Each
tools/list and tools/call goes to the runner's hub over a local socket, with the run's random
token; the hub routes it to the sandbox's MCP servers (no network, no token) or to the runner's
own read_issue, submit and give_up, records it, and answers. This process holds no state and
reaches nothing itself: it cannot read files, run commands or open other connections.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

import mcp_types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from .config import CREDENTIALS, SERVER

LIMIT = 1 << 25  # one line can carry a patch or a long test report


class Hub:
    def __init__(self, address: str, token: str) -> None:
        host, _, port = address.rpartition(":")
        self.host, self.port, self.token = host, int(port), token
        self.lock = asyncio.Lock()
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None

    async def ask(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with self.lock:
            if self.writer is None:
                self.reader, self.writer = await asyncio.open_connection(self.host, self.port, limit=LIMIT)
            assert self.reader is not None
            self.writer.write((json.dumps({**payload, "token": self.token}) + "\n").encode("utf-8"))
            await self.writer.drain()
            line = await self.reader.readline()
        if not line:
            return {"error": "the issue-to-pr runner closed the connection; the run is over"}
        return json.loads(line)


def build(hub: Hub) -> Server:
    async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        data = await hub.ask({"op": "tools"})
        tools = []
        for t in data.get("tools") or []:
            annotations = types.ToolAnnotations(**t["annotations"]) if t.get("annotations") else None
            tools.append(types.Tool(name=t["name"], description=t.get("description") or "",
                                    input_schema=t.get("input_schema") or {"type": "object"}, annotations=annotations))
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        data = await hub.ask({"op": "call", "name": params.name, "arguments": params.arguments or {}})
        if "error" in data:
            return types.CallToolResult(content=[types.TextContent(type="text", text=data["error"])], is_error=True)
        return types.CallToolResult(content=[types.TextContent(type="text", text=data.get("text") or "")],
                                    is_error=bool(data.get("is_error")))

    return Server(SERVER, instructions=(
        "issue-to-pr's tools for one issue: read_issue, then search, read and patch the repository, run one "
        "command or the tests in a sandbox with no network, and finish with submit or give_up. The runner checks "
        "a submitted fix itself."), on_list_tools=list_tools, on_call_tool=call_tool)


async def serve(address: str, token: str) -> None:
    server = build(Hub(address, token))
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main() -> int:
    address = os.environ.pop("ITP_HUB", "")
    token = os.environ.pop("ITP_HUB_TOKEN", "")
    for name in CREDENTIALS:  # this process needs none of them
        os.environ.pop(name, None)
    if not address or not token:
        print("issue-to-pr gateway: ITP_HUB and ITP_HUB_TOKEN are not set; a CLI engine starts this, not a person",
              file=sys.stderr)
        return 2
    asyncio.run(serve(address, token))
    return 0


if __name__ == "__main__":
    sys.exit(main())
