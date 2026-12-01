"""Codex as an engine: the unmodified `codex` binary, `codex exec --json`, with only issue-to-pr's tools.

From OpenAI's documentation (https://learn.chatgpt.com/docs/non-interactive-mode and the
configuration reference):

- `exec --json`: JSONL events on stdout (thread.started, turn.*, item.*, error);
- `--sandbox read-only`, `-c approval_policy="never"`: nothing is approved;
- `-c features.shell_tool=false` turns the command-execution tools off, `-c web_search="disabled"`
  removes web search, `-c features.view_image=false`, `-c features.multi_agent=false`;
- `--ignore-user-config` and `--ignore-rules`: the user's own config.toml (and its MCP servers)
  and execpolicy rules are not loaded; with an API key, CODEX_HOME is also an empty folder;
- `--ephemeral`: no session files; `--skip-git-repo-check`: the CLI runs in an empty folder of
  its own, not in the repository;
- `-c mcp_servers.issue-to-pr.*`: issue-to-pr's gateway is the only MCP server; the hub's
  address and token reach it through `env_vars`, not the command line.

The runner also watches the stream: a `command_execution`, `file_change` or `web_search` item,
or an MCP call to any other server, stops the run at once (runner.py).
"""

from __future__ import annotations

import json

from .config import SERVER
from .events import Event, parse_line

BUILT_IN_ITEMS = ("command_execution", "file_change", "web_search", "image_view", "collab_tool_call")
HUB_VARS = ("ITP_HUB", "ITP_HUB_TOKEN")


def _toml(value: object) -> str:
    """A TOML value from a Python string, list or bool (JSON strings are valid TOML basic strings)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    return json.dumps(str(value))


def codex_command(binary: str, *, python: str, prompt: str, model: str, tool_timeout_s: int) -> list[str]:
    server = f"mcp_servers.{SERVER}"
    overrides = {
        "approval_policy": "never",
        "features.shell_tool": False,
        "features.view_image": False,
        "features.multi_agent": False,
        "web_search": "disabled",
        "project_doc_max_bytes": 0,
        f"{server}.command": python,
        f"{server}.args": ["-m", "issue_to_pr.engines.gateway"],
        f"{server}.env_vars": list(HUB_VARS),
        f"{server}.required": True,
        f"{server}.startup_timeout_sec": 60,
        f"{server}.tool_timeout_sec": tool_timeout_s,
    }
    argv = [binary, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
            "--ignore-user-config", "--ignore-rules"]
    for key, value in overrides.items():
        argv += ["-c", f"{key}={_toml(value)}"]
    if model:
        argv += ["-m", model]
    argv.append(prompt)
    return argv


def allowed(event: Event) -> bool:
    return event.data.get("type") == "mcp_tool_call" and event.data.get("server") == SERVER


class CodexStream:
    """`codex exec --json` events, as the engine runner's events."""

    def __init__(self) -> None:
        self.started: set[str] = set()

    def feed(self, line: str) -> list[Event]:
        data = parse_line(line)
        if data is None:
            return []
        kind = data.get("type")
        if kind == "thread.started":
            return [Event("init", data={"thread_id": data.get("thread_id")})]
        if kind in ("item.started", "item.completed"):
            item = data.get("item") or {}
            itype = str(item.get("type") or "")
            iid = str(item.get("id") or "")
            if itype in BUILT_IN_ITEMS or itype == "mcp_tool_call":
                if iid in self.started:
                    return []
                self.started.add(iid)
                name = f"{item.get('server')}/{item.get('tool')}" if itype == "mcp_tool_call" else itype
                detail = item.get("command") or item.get("query") or item.get("changes") or ""
                return [Event("tool_use", name=name, text=str(detail)[:300],
                              data={"type": itype, "server": item.get("server"), "tool": item.get("tool")})]
            if kind == "item.completed" and itype == "agent_message":
                return [Event("message", text=str(item.get("text") or ""), data={"usage": {}, "tool_uses": 0})]
            if kind == "item.completed" and itype == "error":
                return [Event("error", text=str(item.get("message") or ""))]
            return []
        if kind == "turn.completed":
            return [Event("usage", data=data.get("usage") or {})]
        if kind == "turn.failed":
            return [Event("error", text=str((data.get("error") or {}).get("message") or ""))]
        if kind == "error":
            return [Event("error", text=str(data.get("message") or ""))]
        return []
