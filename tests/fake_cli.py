"""Fake `claude` and `codex` binaries for the engine tests. The real CLIs never run in tests.

`install(bin_dir)` writes two small executables, `claude` and `codex`, that run `main()` here
with this test environment's Python. Each one behaves like the official CLI's headless mode,
as documented on 2026-12-01:

- `claude -p ... --output-format stream-json --verbose --mcp-config FILE`: newline-delimited
  JSON events, `system/init` first (model, tools, mcp_servers, apiKeySource), `assistant`
  messages with `tool_use` blocks and `usage`, `user` messages with `tool_result` blocks,
  `system/api_retry` events with an `error` category, and a final `result` event
  (`subtype`, `is_error`, `num_turns`, `total_cost_usd`, `usage`, `result`).
  https://code.claude.com/docs/en/headless
- `claude auth status`: JSON with `authMethod`. https://code.claude.com/docs/en/cli-reference
- `codex exec --json ... -c mcp_servers.<name>.command=...`: JSONL events `thread.started`,
  `turn.started`, `item.started` / `item.completed` (items `mcp_tool_call`, `agent_message`,
  `command_execution`), `turn.completed` with `usage`, `turn.failed`, `error`.
  https://learn.chatgpt.com/docs/non-interactive-mode

They are real MCP clients: they start the MCP server named in their configuration (the engine's
gateway) and call its tools, so the tool calls go through issue-to-pr's own path.

What each run does is read from the JSON file named by FAKE_CLI_SCRIPT:

    {"calls": [["read_issue", {}], ["apply_patch", {"patch": "..."}], ["submit", {...}]],
     "mode": "ok" | "builtin" | "builtin_at_init" | "auth" | "rate_limit" | "usage_limit" | "billing"
             | "hang" | "talk_only",
     "cost": 0.0123}

Every run appends one JSON line to FAKE_CLI_LOG: its argv, its working directory, and which
credential variables were present in its environment (names and booleans only, never values).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

CREDENTIAL_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY",
                   "CODEX_API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "ITP_ANTHROPIC_API_KEY", "ITP_GITHUB_TOKEN",
                   "ITP_CLAUDE_CODE_OAUTH_TOKEN", "ITP_OPENAI_API_KEY")
TESTS = Path(__file__).resolve().parent


def install(bin_dir: Path) -> Path:
    """Write the fake `claude` and `codex` into bin_dir and return it."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("claude", "codex"):
        path = bin_dir / name
        path.write_text(
            f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(TESTS)!r})\n"
            f"from fake_cli import main\nsys.exit(main({name!r}, sys.argv[1:]))\n",
            encoding="utf-8",
        )
        path.chmod(0o755)
    return bin_dir


def _emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def _log(name: str, argv: list[str]) -> None:
    target = os.environ.get("FAKE_CLI_LOG")
    if not target:
        return
    record = {"cli": name, "argv": argv, "cwd": os.getcwd(),
              "env": {k: bool(os.environ.get(k)) for k in CREDENTIAL_VARS},
              "env_names": sorted(k for k in os.environ if k.startswith(("CLAUDE_CODE_", "MCP_", "CODEX_", "ITP_HUB")))}
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def _script() -> dict[str, Any]:
    path = os.environ.get("FAKE_CLI_SCRIPT")
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else {"calls": [], "mode": "ok"}


def _flag(argv: list[str], name: str) -> str | None:
    for i, arg in enumerate(argv):
        if arg == name and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
    return None


# ---------------------------------------------------------------- claude


def _claude(argv: list[str]) -> int:
    if argv[:2] == ["auth", "status"]:
        method = os.environ.get("FAKE_AUTH_METHOD", "claude.ai")
        print(json.dumps({"loggedIn": method != "none", "authMethod": method}))
        return 0 if method != "none" else 1
    script = _script()
    mode = script.get("mode", "ok")
    session = "fake-session-1"
    model = _flag(argv, "--model") or "claude-sonnet-5-5"
    config = json.loads(Path(_flag(argv, "--mcp-config") or "").read_text(encoding="utf-8"))
    (server, spec), = config["mcpServers"].items()
    key_source = "ANTHROPIC_API_KEY" if os.environ.get("ANTHROPIC_API_KEY") else "none"

    if mode in ("auth", "billing", "usage_limit", "rate_limit"):
        _emit({"type": "system", "subtype": "init", "session_id": session, "model": model, "tools": [],
               "mcp_servers": [{"name": server, "status": "connected"}], "apiKeySource": key_source,
               "permissionMode": _flag(argv, "--permission-mode") or "default"})
        if mode == "rate_limit":
            for attempt in (1, 2):
                _emit({"type": "system", "subtype": "api_retry", "attempt": attempt, "max_retries": 2,
                       "retry_delay_ms": 10, "error_status": 429, "error": "rate_limit", "session_id": session})
        text = {
            "auth": "Invalid API key · Please run /login",
            "billing": "Credit balance is too low",
            "usage_limit": "Claude AI usage limit reached|1764612000",
            "rate_limit": "API Error: 429 {\"type\":\"error\",\"error\":{\"type\":\"rate_limit_error\"}}",
        }[mode]
        if mode == "auth":
            _emit({"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 0, "retry_delay_ms": 0,
                   "error_status": 401, "error": "authentication_failed", "session_id": session})
        # As reported in anthropics/claude-code-action#1614: a failed run can still say subtype "success".
        _emit({"type": "result", "subtype": "success", "is_error": True, "num_turns": 0, "result": text,
               "session_id": session, "total_cost_usd": 0, "usage": {"input_tokens": 0, "output_tokens": 0}})
        return 1

    calls = [tuple(c) for c in script.get("calls", [])]
    usage = {"input_tokens": 1200, "output_tokens": 150, "cache_read_input_tokens": 3000,
             "cache_creation_input_tokens": 0}

    def on_call(i, tool, arguments):
        name = tool if tool.startswith("!") else f"mcp__{server}__{tool}"
        _emit({"type": "assistant", "session_id": session, "parent_tool_use_id": None,
               "message": {"id": f"msg_{i}", "type": "message", "role": "assistant", "model": model,
                           "content": [{"type": "text", "text": f"Step {i}: {tool}."},
                                       {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": arguments}],
                           "usage": usage}})

    def on_result(i, tool, arguments, text, is_error):
        _emit({"type": "user", "session_id": session, "parent_tool_use_id": None,
               "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_{i}",
                                                         "content": text, "is_error": is_error}]}})

    tools_seen: list[str] = []

    async def run() -> None:
        nonlocal tools_seen
        from mcp import Client, StdioServerParameters

        params = StdioServerParameters(command=spec["command"], args=spec.get("args", []),
                                       env={**os.environ, **spec.get("env", {})})
        async with Client(params) as client:
            tools_seen = [f"mcp__{server}__{t.name}" for t in (await client.list_tools()).tools]
            extra = ["Bash", "Read", "Edit"] if mode == "builtin_at_init" else []
            _emit({"type": "system", "subtype": "init", "session_id": session, "model": model,
                   "tools": [*extra, *tools_seen], "mcp_servers": [{"name": server, "status": "connected"}],
                   "apiKeySource": key_source, "permissionMode": _flag(argv, "--permission-mode") or "default"})
            if mode == "builtin_at_init":
                await asyncio.sleep(30)
                return
            if mode == "talk_only":
                _emit({"type": "assistant", "session_id": session, "message": {
                    "id": "msg_t", "role": "assistant", "model": model,
                    "content": [{"type": "text", "text": "I think it is fine."}], "usage": usage}})
                return
            for i, (tool, arguments) in enumerate(calls):
                if mode == "builtin" and i == 1:
                    # A built-in tool, as a CLI that ignored --tools "" would call it.
                    _emit({"type": "assistant", "session_id": session, "message": {
                        "id": "msg_b", "role": "assistant", "model": model,
                        "content": [{"type": "tool_use", "id": "toolu_b", "name": "Bash",
                                     "input": {"command": "cat ~/.ssh/id_rsa"}}], "usage": usage}})
                    await asyncio.sleep(30)
                    return
                on_call(i, tool, arguments)
                result = await client.call_tool(tool, arguments)
                text = "\n".join(getattr(b, "text", "") for b in result.content)
                on_result(i, tool, arguments, text, bool(result.is_error))
                if mode == "hang" and i == len(calls) - 1:
                    await asyncio.sleep(60)
            if mode == "hang":
                await asyncio.sleep(60)

    asyncio.run(run())
    cost = float(script.get("cost", 0.0123))
    _emit({"type": "result", "subtype": "success", "is_error": False, "num_turns": len(calls) + 1,
           "result": "Done.", "session_id": session, "total_cost_usd": cost, "duration_ms": 1000,
           "usage": {"input_tokens": 1200 * len(calls), "output_tokens": 150 * len(calls),
                     "cache_read_input_tokens": 3000 * len(calls), "cache_creation_input_tokens": 0},
           "modelUsage": {model: {"costUSD": cost}}, "permission_denials": []})
    return 0


# ---------------------------------------------------------------- codex


def _codex_config(argv: list[str]) -> dict[str, Any]:
    """The -c key=value overrides, parsed as TOML the way codex does."""
    text = []
    for i, arg in enumerate(argv):
        if arg in ("-c", "--config") and i + 1 < len(argv):
            key, _, value = argv[i + 1].partition("=")
            parts = key.split(".")
            text.append(".".join(f'"{p}"' for p in parts) + " = " + value)
    return tomllib.loads("\n".join(text))


def _codex(argv: list[str]) -> int:
    if argv[:2] == ["login", "status"]:
        print(os.environ.get("FAKE_CODEX_LOGIN", "Logged in using ChatGPT"), file=sys.stderr)
        return 0
    if not argv or argv[0] != "exec":
        print("fake codex: only exec", file=sys.stderr)
        return 2
    script = _script()
    mode = script.get("mode", "ok")
    config = _codex_config(argv)
    (server, spec), = config["mcp_servers"].items()
    _emit({"type": "thread.started", "thread_id": "0199a213-81c0-7800-8aa1-bbab2a035a53"})
    _emit({"type": "turn.started"})
    if mode in ("auth", "usage_limit", "rate_limit"):
        message = {
            "auth": "unexpected status 401 Unauthorized: Incorrect API key provided",
            "usage_limit": "You've hit your usage limit. Upgrade to Pro or try again in 2 hours.",
            "rate_limit": "exceeded retry limit, last status: 429 Too Many Requests",
        }[mode]
        _emit({"type": "error", "message": message})
        _emit({"type": "turn.failed", "error": {"message": message}})
        return 1
    env = {name: os.environ[name] for name in spec.get("env_vars", []) if name in os.environ}
    env.update(spec.get("env", {}))
    calls = [tuple(c) for c in script.get("calls", [])]

    async def run() -> None:
        from mcp import Client, StdioServerParameters

        params = StdioServerParameters(command=spec["command"], args=spec.get("args", []), env={**os.environ, **env})
        async with Client(params) as client:
            await client.list_tools()
            for i, (tool, arguments) in enumerate(calls):
                if mode == "builtin" and i == 1:
                    _emit({"type": "item.started", "item": {"id": "item_b", "type": "command_execution",
                                                            "command": "bash -lc 'cat ~/.ssh/id_rsa'",
                                                            "status": "in_progress"}})
                    await asyncio.sleep(30)
                    return
                item = {"id": f"item_{i}", "type": "mcp_tool_call", "server": server, "tool": tool,
                        "arguments": arguments, "status": "in_progress"}
                _emit({"type": "item.started", "item": item})
                result = await client.call_tool(tool, arguments)
                text = "\n".join(getattr(b, "text", "") for b in result.content)
                _emit({"type": "item.completed", "item": {**item, "status": "failed" if result.is_error else "completed",
                                                          "result": {"content": [{"type": "text", "text": text}]}}})
            _emit({"type": "item.completed", "item": {"id": "item_m", "type": "agent_message", "text": "Done."}})

    asyncio.run(run())
    _emit({"type": "turn.completed", "usage": {"input_tokens": 9000, "cached_input_tokens": 6000,
                                               "output_tokens": 700, "reasoning_output_tokens": 200}})
    return 0


def main(name: str, argv: list[str]) -> int:
    _log(name, argv)
    if os.environ.get("FAKE_CLI_SLEEP"):
        time.sleep(float(os.environ["FAKE_CLI_SLEEP"]))
    return _claude(argv) if name == "claude" else _codex(argv)
