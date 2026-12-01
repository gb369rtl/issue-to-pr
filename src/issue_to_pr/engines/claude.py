"""Claude Code as an engine: the unmodified `claude` binary, headless, with only issue-to-pr's tools.

The command follows the hardening in Anthropic's own documentation
(https://code.claude.com/docs/en/headless, /cli-reference, /permissions):

- `-p --output-format stream-json --verbose`: one JSON event per line, so the runner sees every
  tool call as it happens;
- `--tools ""` turns every built-in tool off (Bash, Read, Edit, WebFetch, ...), and
  `--disallowedTools` names the main ones again; `--allowedTools` lists exactly issue-to-pr's
  MCP tools, and `--permission-mode dontAsk --permission-prompts none` denies anything else;
- `--strict-mcp-config --mcp-config <file>`: only issue-to-pr's server, never the repository's
  `.mcp.json` or the user's own servers;
- the repository's hooks and settings never load: the CLI runs in an empty folder of its own,
  with `--setting-sources user --settings '{"disableAllHooks": true}'`, or `--bare` when it
  bills an API key (bare mode cannot use a plan sign-in: "In bare mode, Claude Code never
  reads OAuth credentials or the system keychain");
- `--max-turns`, `--max-budget-usd` (API billing) and `--no-session-persistence`.

The runner also watches the stream: a built-in tool in the `system/init` tool list, or any
`tool_use` that is not one of issue-to-pr's tools, stops the run at once (runner.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import SERVER
from .events import Event, parse_line

PREFIX = f"mcp__{SERVER}__"
# Built-in tools that act on the machine; one of these in the init list means `--tools ""` did not hold.
BUILT_IN = ("Bash", "BashOutput", "KillShell", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead",
            "Glob", "Grep", "LS", "WebFetch", "WebSearch", "Task", "Agent", "PowerShell", "Monitor", "Skill",
            "SlashCommand")
DISALLOWED = ("Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob", "Grep", "WebFetch", "WebSearch",
              "Task", "Agent")
# Tools Claude Code keeps that touch nothing: EndConversation stays while MCP tools remain (cli-reference, --tools).
HARMLESS = ("EndConversation",)


def claude_command(binary: str, *, mcp_config: Path, tools: list[str], prompt: str, system: str, max_turns: int,
                   max_budget_usd: float | None, bare: bool, model: str) -> list[str]:
    argv = [binary, "-p"]
    if bare:
        argv.append("--bare")
    argv += [
        "--output-format", "stream-json", "--verbose",
        "--strict-mcp-config", "--mcp-config", str(mcp_config),
        "--tools", "",
        "--allowedTools", ",".join(PREFIX + t for t in tools),
        "--disallowedTools", ",".join(DISALLOWED),
        "--permission-mode", "dontAsk",
        "--permission-prompts", "none",
        "--max-turns", str(max_turns),
        "--no-session-persistence",
        "--append-system-prompt", system,
    ]
    if not bare:
        argv += ["--setting-sources", "user", "--settings", json.dumps({"disableAllHooks": True})]
    if max_budget_usd is not None:
        argv += ["--max-budget-usd", f"{max_budget_usd:.2f}"]
    if model:
        argv += ["--model", model]
    argv.append(prompt)
    return argv


def mcp_config(python: str, hub_env: dict[str, str], timeout_ms: int) -> dict[str, Any]:
    """The one MCP server Claude Code may load: issue-to-pr's gateway, which relays to the runner."""
    return {"mcpServers": {SERVER: {"type": "stdio", "command": python, "args": ["-m", "issue_to_pr.engines.gateway"],
                                    "env": hub_env, "timeout": timeout_ms}}}


def environment(timeout_ms: int) -> dict[str, str]:
    """Settings for the CLI's own process: no automatic backgrounding of a long check, whose result
    a `-p` run would lose; a tool time limit as long as the run's; no self-update mid-run."""
    return {"CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
            "MCP_TOOL_TIMEOUT": str(timeout_ms), "MCP_TIMEOUT": "60000", "DISABLE_AUTOUPDATER": "1"}


def allowed(event: Event) -> bool:
    return event.name.startswith(PREFIX) or event.name in HARMLESS


def unexpected_at_init(tools: list[str]) -> tuple[list[str], list[str]]:
    """Tools in the init list that are not issue-to-pr's: (built-in or other servers' tools, anything else)."""
    other = [t for t in tools if not t.startswith(PREFIX) and t not in HARMLESS]
    bad = [t for t in other if t in BUILT_IN or t.startswith("mcp__")]
    return bad, [t for t in other if t not in bad]


class ClaudeStream:
    """Claude Code's stream-json events, as the engine runner's events."""

    def __init__(self) -> None:
        self.seen_messages: set[str] = set()

    def feed(self, line: str) -> list[Event]:
        data = parse_line(line)
        if data is None:
            return []
        kind, subtype = data.get("type"), data.get("subtype")
        if kind == "system" and subtype == "init":
            return [Event("init", data={"tools": list(data.get("tools") or []), "model": data.get("model") or "",
                                        "mcp_servers": data.get("mcp_servers") or [],
                                        "mcp_server_errors": data.get("mcp_server_errors") or [],
                                        "api_key_source": data.get("apiKeySource")})]
        if kind == "system" and subtype == "api_retry":
            return [Event("retry", text=str(data.get("error") or ""),
                          data={"error": data.get("error"), "error_status": data.get("error_status")})]
        if kind == "assistant":
            message = data.get("message") or {}
            blocks = message.get("content") or []
            events = [Event("tool_use", name=str(b.get("name") or ""), data={"input": b.get("input") or {}})
                      for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            text = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
            mid = str(message.get("id") or "")
            # One API message can arrive as several events, each repeating its usage: count it once.
            usage = message.get("usage") if mid not in self.seen_messages else None
            self.seen_messages.add(mid)
            events.insert(0, Event("message", text=text, data={"id": mid, "usage": usage or {},
                                                               "model": message.get("model") or "",
                                                               "tool_uses": len(events)}))
            return events
        if kind == "result":
            return [Event("result", text=str(data.get("result") or ""), data=data)]
        return []
