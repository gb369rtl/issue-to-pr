"""Which way a CLI engine's run bills, decided and said in a sentence before the run starts.

The vendors' rules this follows (quoted in docs/engines.md, with sources):

- Claude Code: "In non-interactive mode (`-p`), the key is always used when present", ahead of
  a token from `claude setup-token` or a Claude plan sign-in. A user who had a Max plan and an
  ANTHROPIC_API_KEY in their shell was billed $1,800+ in two days (anthropics/claude-code#37686).
  So when a key sits beside a plan, the sentence says the run bills the API, and `--billing plan`
  takes the key out of the CLI's environment.
- Codex: "The right way to authenticate automation is with an API key", and for a ChatGPT
  sign-in in CI: "Do not use this workflow for public or open-source repositories." So in CI
  (the GitHub Action) codex-cli needs an API key; a ChatGPT sign-in is for local runs only.

issue-to-pr never reads a CLI's login or credential files. It only decides which of the user's
own environment variables the CLI's process gets, and asks the CLI itself (`claude auth status`,
`codex login status`) which sign-in it has when no key or token is given.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from .config import EngineConfig

CLOUD = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
OPENAI_CI_RULE = ("OpenAI: \"The right way to authenticate automation is with an API key\", and for a ChatGPT "
                  "sign-in in CI, \"Do not use this workflow for public or open-source repositories\" "
                  "(https://learn.chatgpt.com/docs/auth/ci-cd-auth)")


@dataclass(frozen=True)
class Billing:
    engine: str
    route: str  # api | plan-token | login | cloud
    sentence: str
    problem: str = ""  # set: the run must not start, and this says why
    env: dict[str, str] = field(default_factory=dict, repr=False)  # set in the CLI's environment
    drop: tuple[str, ...] = ()  # taken out of the CLI's environment

    @property
    def plan(self) -> bool:
        """Billed to a subscription plan rather than per token in dollars (as far as we can tell)."""
        return self.route in ("plan-token", "login")


def _truthy(value: str | None) -> bool:
    return bool(value) and value.strip().lower() not in ("0", "false", "no", "")


def decide(config: EngineConfig, environ: Mapping[str, str], auth_status: str | None = None) -> Billing:
    """How `config`'s run bills, given the environment and, if it was asked, what the CLI says of its sign-in."""
    if config.name == "claude-cli":
        return _claude(config, environ, auth_status)
    return _codex(config, environ, auth_status)


def _claude(config: EngineConfig, environ: Mapping[str, str], status: str | None) -> Billing:
    name = config.name
    if any(_truthy(environ.get(v)) for v in CLOUD):
        return Billing(name, "cloud", "This run bills your cloud provider account (Amazon Bedrock, Google Cloud or "
                                      "Microsoft Foundry), as `claude` is configured on this machine.")
    key = config.api_key or environ.get("ANTHROPIC_API_KEY", "") or environ.get("ANTHROPIC_AUTH_TOKEN", "")
    drop_keys = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
    if config.billing == "api" or (config.billing == "auto" and key and not config.oauth_token):
        if not key:
            return Billing(name, "api", "", problem="billing `api` needs ANTHROPIC_API_KEY in the environment")
        why = ("" if config.billing == "api" else
               " ANTHROPIC_API_KEY is set, and `claude -p` always uses the key when one is present, so this run "
               "does not use your Claude plan. To use the plan instead, unset the key or pass `--billing plan`.")
        return Billing(name, "api", "This run bills your Anthropic API account, per token, not your Claude plan." + why,
                       env={"ANTHROPIC_API_KEY": key}, drop=("ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"))
    removed = (" ANTHROPIC_API_KEY is set in this environment but was removed for this run, so it cannot bill "
               "your API account.") if key and not config.api_key else ""
    if config.oauth_token:
        return Billing(name, "plan-token",
                       "This run uses your Claude plan through the token you made with `claude setup-token`: it "
                       "draws on your plan's usage limits, with no API charges." + removed,
                       env={"CLAUDE_CODE_OAUTH_TOKEN": config.oauth_token}, drop=drop_keys)
    if environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return Billing(name, "plan-token",
                       "This run uses your Claude plan through CLAUDE_CODE_OAUTH_TOKEN (a token from "
                       "`claude setup-token`): it draws on your plan's usage limits, with no API charges." + removed,
                       env={"CLAUDE_CODE_OAUTH_TOKEN": environ["CLAUDE_CODE_OAUTH_TOKEN"]}, drop=drop_keys)
    method = (status or "").strip()
    if method == "none":
        return Billing(name, "login", "", drop=drop_keys,
                       problem="`claude` is not signed in on this machine (`claude auth status` says so). Run "
                               "`claude` and sign in, or make a token with `claude setup-token`, then try again")
    if method in ("api_key", "api_key_helper"):
        return Billing(name, "api", "This run bills the Anthropic API key that `claude` itself is configured with "
                                    f"(`claude auth status`: {method}), per token, not a Claude plan." + removed,
                       drop=drop_keys)
    if method == "third_party":
        return Billing(name, "cloud", "This run bills the provider `claude` is configured with "
                                      "(`claude auth status`: third_party)." + removed, drop=drop_keys)
    said = f" (`claude auth status`: {method})" if method else ""
    return Billing(name, "login",
                   f"This run uses the Claude plan `claude` is signed in with on this machine{said}: it draws on "
                   "your plan's usage limits, with no API charges." + removed, drop=drop_keys)


def _codex(config: EngineConfig, environ: Mapping[str, str], status: str | None) -> Billing:
    name = config.name
    key = config.api_key or environ.get("CODEX_API_KEY", "") or environ.get("OPENAI_API_KEY", "")
    drop_keys = ("OPENAI_API_KEY", "CODEX_API_KEY")
    if config.billing == "plan" and config.ci:
        key = ""
    if config.billing == "api" or (config.billing == "auto" and key) or (config.ci and key):
        if not key:
            return Billing(name, "api", "", problem="billing `api` needs OPENAI_API_KEY (or CODEX_API_KEY) in the environment")
        why = "" if config.billing == "api" or config.ci else (
            " An OpenAI key is set, and `codex exec` uses it, so this run does not use your ChatGPT plan. To use "
            "the plan instead (local runs only), unset the key or pass `--billing plan`.")
        return Billing(name, "api", "This run bills your OpenAI API account, per token, not your ChatGPT plan "
                                    "(the key is given to `codex exec` as CODEX_API_KEY for this run only)." + why,
                       env={"CODEX_API_KEY": key}, drop=("OPENAI_API_KEY",))
    if config.ci:
        return Billing(name, "login", "", drop=drop_keys, problem=(
            "codex-cli in a GitHub Action needs an OpenAI API key: set the `openai-api-key` input from a repository "
            "secret. " + OPENAI_CI_RULE + ". A ChatGPT sign-in works only in local mode (`issue-to-pr watch` or "
            "`issue-to-pr run` on your own machine)"))
    removed = (" An OpenAI key is set in this environment but was removed for this run."
               if key and not config.api_key else "")
    text = (status or "").strip()
    if "not logged in" in text.lower():
        return Billing(name, "login", "", drop=drop_keys,
                       problem="`codex` is not signed in on this machine (`codex login status` says so). Run "
                               "`codex login`, then try again")
    if "api key" in text.lower():
        return Billing(name, "api", "This run bills the OpenAI API key `codex` is signed in with "
                                    "(`codex login status`), per token." + removed, drop=drop_keys)
    return Billing(name, "login",
                   "This run uses your saved Codex sign-in on this machine: signed in with ChatGPT, it draws on "
                   "your ChatGPT plan's Codex allowance, with no API charges. A ChatGPT sign-in is for local runs only, never CI on a "
                   "public repository." + removed, drop=drop_keys)
