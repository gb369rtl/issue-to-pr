"""Which engine drives the agent, and the few settings a CLI engine takes."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field

# api: this process calls the model's API (the default, and the only engine the web app offers).
# claude-cli / codex-cli: the user's own, unmodified official CLI, run headless on their machine or runner.
ENGINES = ("api", "claude-cli", "codex-cli")
CLI_ENGINES = ("claude-cli", "codex-cli")
BILLINGS = ("auto", "plan", "api")
SERVER = "issue-to-pr"  # the MCP server name the CLI sees; its tools are mcp__issue-to-pr__<tool> in Claude Code

BINARIES = {"claude-cli": "claude", "codex-cli": "codex"}
INSTALL = {
    "claude-cli": "https://code.claude.com/docs/en/setup (or npm install -g @anthropic-ai/claude-code)",
    "codex-cli": "npm install -g @openai/codex (https://developers.openai.com/codex/cli)",
}

# Credentials of any kind that a CLI engine's process must not inherit from this one. Each engine
# then gets back only the one credential its billing route needs (billing.py).
CREDENTIALS = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "GITHUB_APP_PRIVATE_KEY_PATH",
    "GITHUB_WEBHOOK_SECRET", "ITP_ANTHROPIC_API_KEY", "ITP_GITHUB_TOKEN", "ITP_CLAUDE_CODE_OAUTH_TOKEN",
    "ITP_OPENAI_API_KEY", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
)


@dataclass(frozen=True)
class EngineConfig:
    """A CLI engine's settings. `api_key` and `oauth_token` are the user's own, held in memory only.

    billing: "auto" bills what the CLI itself would (an API key in the environment wins, as it does
    for `claude -p`), and says so before the run; "plan" takes any API key out of the CLI's
    environment so it uses its sign-in; "api" requires a key and bills it.
    """

    name: str
    binary: str | None = None  # a path; default: `claude` or `codex` found on PATH
    model: str = ""  # passed to the CLI's --model / -m; empty: the CLI's own default
    billing: str = "auto"
    api_key: str = field(default="", repr=False)
    oauth_token: str = field(default="", repr=False)  # CLAUDE_CODE_OAUTH_TOKEN, from the user's `claude setup-token`
    ci: bool = False  # running in CI (a GitHub Action): Codex then needs an API key
    grace_s: float = 20.0  # how long the CLI may take to exit by itself once the runner has its answer

    def __post_init__(self) -> None:
        if self.name not in CLI_ENGINES:
            raise ValueError(f"unknown CLI engine {self.name!r}; choose one of {', '.join(CLI_ENGINES)}")
        if self.billing not in BILLINGS:
            raise ValueError(f"billing must be one of {', '.join(BILLINGS)}, not {self.billing!r}")

    @property
    def command_name(self) -> str:
        return BINARIES[self.name]


def find_binary(config: EngineConfig, environ: Mapping[str, str]) -> str | None:
    """The CLI to run: the configured path, else the official command on PATH."""
    if config.binary:
        return config.binary if os.path.isfile(config.binary) and os.access(config.binary, os.X_OK) else None
    return shutil.which(config.command_name, path=environ.get("PATH"))


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """This process's environment without any credential: the base of every CLI engine's environment."""
    return {k: v for k, v in environ.items() if k not in CREDENTIALS}
