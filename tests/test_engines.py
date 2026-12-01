"""CLI engines: the user's own `claude` or `codex`, run headless, acting only through issue-to-pr's tools.

The real CLIs never run here. tests/fake_cli.py stands in for both: it prints the documented
event formats and is a real MCP client, so its tool calls go through the engine's gateway, the
runner's hub and the sandbox's MCP servers exactly as the real CLI's would. These tests use the
local sandbox, so they need no Docker; the verdict is the same ExternalVerifier either way.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from fake_cli import install
from test_agent_loop import FIX, REPRO, SUBMIT, TEST_ID

from issue_to_pr.agent.prompts import SYSTEM
from issue_to_pr.agent.runner import Budget
from issue_to_pr.engines import CliEngine, EngineConfig, EngineError, decide_billing
from issue_to_pr.engines.claude import claude_command
from issue_to_pr.engines.errors import classify
from issue_to_pr.issue import Issue
from issue_to_pr.llm import ScriptedLLM, Turn
from issue_to_pr.orchestrate import solve_issue
from issue_to_pr.sandbox.local import LocalSandbox
from issue_to_pr.store import RunStore

ISSUE = Issue(number=7, title="format_duration drops the seconds", body="format_duration(90) gives '1m', expected '1m30s'.")
CALLS = [
    ["read_issue", {}],
    ["apply_patch", {"patch": REPRO}],
    ["run_tests", {"selection": [TEST_ID]}],
    ["apply_patch", {"patch": FIX}],
    ["submit", SUBMIT],
]
FAKE_KEY = "sk-ant-test-" + "EngineK3yN0tR34l" * 2
FAKE_TOKEN = "sk-ant-oat01-" + "T0k3nFr0mS3tupT0k3n" * 2
FAKE_OPENAI = "sk-proj-test-" + "N0tAnOp3nAIK3y" * 2


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    """The fake CLIs in their own folder, a scenario file and a log of every invocation."""
    bin_dir = install(tmp_path / "fakebin")
    log = tmp_path / "cli-log.jsonl"
    script = tmp_path / "scenario.json"
    monkeypatch.setenv("FAKE_CLI_LOG", str(log))
    monkeypatch.setenv("FAKE_CLI_SCRIPT", str(script))

    class Fakes:
        claude = str(bin_dir / "claude")
        codex = str(bin_dir / "codex")

        def scenario(self, calls=CALLS, mode="ok", cost=0.0123):
            script.write_text(json.dumps({"calls": calls, "mode": mode, "cost": cost}), encoding="utf-8")

        def runs(self):
            return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    return Fakes()


def environ(**extra: str) -> dict[str, str]:
    """A clean environment for the CLI: PATH, HOME and the fakes' own settings, plus what the test names."""
    fake = {k: v for k, v in os.environ.items() if k.startswith("FAKE_")}
    return {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/tmp"), **fake, **extra}


def solve(demo_repo, tmp_path, *, engine=None, llm=None, budget=Budget(), folder="run"):
    store = RunStore(tmp_path / folder / "runs.sqlite3")
    scratch = tmp_path / folder / "scratch"
    scratch.mkdir(parents=True)
    sandbox = LocalSandbox(repo=demo_repo, name="demo", scratch=scratch)
    outcome = asyncio.run(solve_issue(repo=demo_repo, issue=ISSUE, llm=llm, engine=engine, store=store,
                                      repository="demo", sandbox=sandbox, budget=budget))
    return outcome, store


def claude_engine(fakes, **kw) -> CliEngine:
    env = kw.pop("env", environ())
    return CliEngine(EngineConfig("claude-cli", binary=fakes.claude, **kw), environ=env)


def codex_engine(fakes, **kw) -> CliEngine:
    env = kw.pop("env", environ())
    return CliEngine(EngineConfig("codex-cli", binary=fakes.codex, **kw), environ=env)


# ---------------------------------------------------------------- which way a run bills, said before it starts


def test_an_api_key_beside_a_claude_login_bills_the_api_and_says_so():
    billing = decide_billing(EngineConfig("claude-cli"), environ(ANTHROPIC_API_KEY=FAKE_KEY))
    assert billing.route == "api" and not billing.problem
    assert "bills your Anthropic API account" in billing.sentence and "not your Claude plan" in billing.sentence
    assert "ANTHROPIC_API_KEY" in billing.sentence and FAKE_KEY not in billing.sentence
    # Asked for the plan, the key is taken out of the CLI's environment, and the sentence says so.
    plan = decide_billing(EngineConfig("claude-cli", billing="plan"), environ(ANTHROPIC_API_KEY=FAKE_KEY), "claude.ai")
    assert plan.route == "login" and "ANTHROPIC_API_KEY" in plan.drop
    assert "was removed for this run" in plan.sentence and "Claude plan" in plan.sentence


def test_the_users_own_setup_token_bills_their_plan():
    billing = decide_billing(EngineConfig("claude-cli", oauth_token=FAKE_TOKEN), environ())
    assert billing.route == "plan-token" and billing.env == {"CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN}
    assert "claude setup-token" in billing.sentence and FAKE_TOKEN not in billing.sentence
    assert FAKE_TOKEN not in repr(billing)


def test_a_setup_token_already_in_the_shell_reaches_the_cli():
    billing = decide_billing(EngineConfig("claude-cli", billing="plan"),
                             environ(CLAUDE_CODE_OAUTH_TOKEN=FAKE_TOKEN, ANTHROPIC_API_KEY=FAKE_KEY))
    assert billing.route == "plan-token" and billing.env == {"CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN}
    assert "ANTHROPIC_API_KEY" in billing.drop


def test_a_claude_that_is_not_signed_in_is_refused_before_it_runs():
    billing = decide_billing(EngineConfig("claude-cli"), environ(), "none")
    assert billing.problem and "not signed in" in billing.problem


def test_codex_in_ci_needs_an_api_key():
    billing = decide_billing(EngineConfig("codex-cli", ci=True), environ())
    assert "Do not use this workflow for public or open-source repositories" in billing.problem
    assert "openai-api-key" in billing.problem and "local mode" in billing.problem
    ci = decide_billing(EngineConfig("codex-cli", ci=True, api_key=FAKE_OPENAI), environ())
    assert ci.route == "api" and ci.env["CODEX_API_KEY"] == FAKE_OPENAI and not ci.problem


def test_codex_bills_the_api_when_a_key_is_set_and_the_chatgpt_login_only_locally():
    keyed = decide_billing(EngineConfig("codex-cli"), environ(OPENAI_API_KEY=FAKE_OPENAI))
    assert keyed.route == "api" and "bills your OpenAI API account" in keyed.sentence and "not your ChatGPT plan" in keyed.sentence
    local = decide_billing(EngineConfig("codex-cli"), environ(), "Logged in using ChatGPT")
    assert local.route == "login" and "ChatGPT plan" in local.sentence and not local.problem


# ---------------------------------------------------------------- the command: unmodified binary, locked down


def test_the_claude_command_turns_built_in_tools_off_and_allows_only_ours(tmp_path):
    tools = ["apply_patch", "read_file", "run", "submit", "give_up"]
    argv = claude_command("claude", mcp_config=tmp_path / "mcp.json", tools=tools, prompt="Fix it.",
                          system=SYSTEM, max_turns=100, max_budget_usd=0.5, bare=False, model="")

    def value(flag):
        return argv[argv.index(flag) + 1]

    assert argv[:2] == ["claude", "-p"]
    assert value("--output-format") == "stream-json" and "--verbose" in argv
    assert value("--tools") == ""  # every built-in tool off
    assert value("--allowedTools").split(",") == [f"mcp__issue-to-pr__{t}" for t in tools]
    assert {"Bash", "Read", "Edit", "Write", "WebFetch", "WebSearch"} <= set(value("--disallowedTools").split(","))
    assert "--strict-mcp-config" in argv and value("--mcp-config") == str(tmp_path / "mcp.json")
    assert value("--permission-mode") == "dontAsk" and value("--permission-prompts") == "none"
    assert value("--setting-sources") == "user" and json.loads(value("--settings")) == {"disableAllHooks": True}
    assert value("--max-turns") == "100" and value("--max-budget-usd") == "0.50"
    assert "--no-session-persistence" in argv and value("--append-system-prompt") == SYSTEM
    assert argv[-1] == "Fix it." and "--bare" not in argv
    # On an API key, bare mode: no hooks, plugins, CLAUDE.md or MCP servers but ours.
    bare = claude_command("claude", mcp_config=tmp_path / "mcp.json", tools=tools, prompt="Fix it.",
                          system=SYSTEM, max_turns=100, max_budget_usd=None, bare=True, model="sonnet")
    assert "--bare" in bare and "--max-budget-usd" not in bare and bare[bare.index("--model") + 1] == "sonnet"


# ---------------------------------------------------------------- a run through the fake CLI


def test_a_claude_cli_run_fixes_the_issue_through_the_runners_tools(demo_repo, tmp_path, fakes, monkeypatch):
    fakes.scenario()
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_not_for_the_cli")
    engine = claude_engine(fakes, env=environ(CLAUDE_CODE_OAUTH_TOKEN="x" * 40, GITHUB_TOKEN="ghs_not_for_the_cli"),
                           oauth_token=FAKE_TOKEN)
    outcome, store = solve(demo_repo, tmp_path, engine=engine)

    assert outcome.result.status == "resolved", outcome.result.reason
    assert outcome.ready_for_pr and outcome.checks[-1]["reproducing_test"] == TEST_ID
    run = store.run(outcome.result.run_id)
    assert run["provider"] == "claude-cli"
    (cli,) = fakes.runs()
    argv = cli["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    allowed = argv[argv.index("--allowedTools") + 1].split(",")
    assert "mcp__issue-to-pr__submit" in allowed and all(t.startswith("mcp__issue-to-pr__") for t in allowed)
    # The CLI ran in an empty folder of its own, not in the repository, and got only its own credential.
    assert cli["cwd"] != str(demo_repo) and "itp-engine-" in cli["cwd"]
    assert cli["env"]["CLAUDE_CODE_OAUTH_TOKEN"] and not cli["env"]["GITHUB_TOKEN"] and not cli["env"]["ANTHROPIC_API_KEY"]
    assert "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS" in cli["env_names"]
    # Every tool call is in the trajectory, as with the API engine; the issue reached the CLI as a tool result.
    steps = store.steps(outcome.result.run_id)
    tools = [s["name"] for s in steps if s["kind"] == "tool"]
    assert tools == ["read_issue", "apply_patch", "run_tests", "apply_patch"]
    config = json.loads(next(s for s in steps if s["kind"] == "config")["arguments"])
    assert config["engine"] == "claude-cli" and "claude setup-token" in config["billing"]
    assert FAKE_TOKEN not in json.dumps(config)
    assert any(s["kind"] == "model" for s in steps)
    assert json.loads(run["result_json"])["engine"]["billing"] == "plan-token"


def test_a_codex_cli_run_fixes_the_issue_through_the_runners_tools(demo_repo, tmp_path, fakes):
    fakes.scenario()
    engine = codex_engine(fakes, env=environ(OPENAI_API_KEY=FAKE_OPENAI))
    outcome, store = solve(demo_repo, tmp_path, engine=engine)

    assert outcome.result.status == "resolved", outcome.result.reason
    (cli,) = fakes.runs()
    argv = cli["argv"]
    assert argv[:2] == ["exec", "--json"]
    configs = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
    assert "features.shell_tool=false" in configs and 'web_search="disabled"' in configs
    assert 'approval_policy="never"' in configs
    assert argv[argv.index("--sandbox") + 1] == "read-only" and "--ephemeral" in argv and "--ignore-user-config" in argv
    assert cli["env"]["CODEX_API_KEY"] and not cli["env"]["OPENAI_API_KEY"]
    # The hub's address and token reach the gateway through env_vars, not on the command line.
    assert not any("ITP_HUB_TOKEN=" in a or "hub_token" in a for a in argv)
    assert store.run(outcome.result.run_id)["provider"] == "codex-cli"
    # turn.completed's input_tokens (9,000) include the cached ones (6,000), kept apart as for Anthropic.
    usage = outcome.result.usage
    assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (3000, 6000, 700)


def test_the_verdict_is_the_same_whichever_engine_drove_the_agent(demo_repo, tmp_path, fakes):
    script = [Turn(tool_calls=[(name, args)]) for name, args in CALLS[1:]]
    api, _ = solve(demo_repo, tmp_path, llm=ScriptedLLM(script), folder="api")
    fakes.scenario()
    claude, _ = solve(demo_repo, tmp_path, engine=claude_engine(fakes, env=environ(ANTHROPIC_API_KEY=FAKE_KEY)),
                      folder="claude")
    codex, _ = solve(demo_repo, tmp_path, engine=codex_engine(fakes, env=environ(CODEX_API_KEY=FAKE_OPENAI)),
                     folder="codex")

    def verdict(outcome):
        return {k: v for k, v in outcome.checks[-1].items() if k != "attempt"}

    assert api.result.status == claude.result.status == codex.result.status == "resolved"
    assert verdict(api) == verdict(claude) == verdict(codex)
    assert api.patch == claude.patch == codex.patch


# ---------------------------------------------------------------- built-in tools: refused and flagged


@pytest.mark.parametrize("which", ["claude", "codex"])
def test_a_built_in_tool_use_stops_the_run(demo_repo, tmp_path, fakes, which):
    fakes.scenario(mode="builtin")
    engine = claude_engine(fakes, env=environ(ANTHROPIC_API_KEY=FAKE_KEY)) if which == "claude" else \
        codex_engine(fakes, env=environ(CODEX_API_KEY=FAKE_OPENAI))
    outcome, store = solve(demo_repo, tmp_path, engine=engine, budget=Budget(max_seconds=120))

    assert outcome.result.status == "blocked"
    assert "built-in" in outcome.result.reason and ("Bash" in outcome.result.reason or "command_execution" in outcome.result.reason)
    assert not outcome.ready_for_pr
    flagged = [s for s in store.steps(outcome.result.run_id) if s["kind"] == "control" and s["name"] == "blocked"]
    assert len(flagged) == 1 and flagged[0]["is_error"]
    # Stopped at once, not after the fake's 30-second sleep.
    assert outcome.result.duration_s < 25


def test_a_claude_that_starts_with_its_built_in_tools_on_is_stopped_before_it_acts(demo_repo, tmp_path, fakes):
    fakes.scenario(mode="builtin_at_init")
    outcome, store = solve(demo_repo, tmp_path, engine=claude_engine(fakes, env=environ(ANTHROPIC_API_KEY=FAKE_KEY)))
    assert outcome.result.status == "blocked" and "Bash" in outcome.result.reason
    assert not [s for s in store.steps(outcome.result.run_id) if s["kind"] == "tool"]


# ---------------------------------------------------------------- limits and failures, in plain words


def test_the_time_limit_stops_a_cli_that_hangs(demo_repo, tmp_path, fakes):
    fakes.scenario(calls=CALLS[:2], mode="hang")
    outcome, _ = solve(demo_repo, tmp_path, engine=claude_engine(fakes, env=environ(ANTHROPIC_API_KEY=FAKE_KEY)),
                       budget=Budget(max_seconds=8))
    assert outcome.result.status == "out_of_budget" and "time limit" in outcome.result.reason
    assert outcome.result.duration_s < 30


def test_a_cli_that_stops_without_submitting_fails_plainly(demo_repo, tmp_path, fakes):
    fakes.scenario(mode="talk_only")
    outcome, _ = solve(demo_repo, tmp_path, engine=claude_engine(fakes, env=environ(ANTHROPIC_API_KEY=FAKE_KEY)))
    assert outcome.result.status == "failed" and "without submitting or giving up" in outcome.result.reason


@pytest.mark.parametrize("which, mode, kind, words", [
    ("claude", "auth", "auth", "not a rate limit"),
    ("claude", "rate_limit", "rate_limit", "not a bad login"),
    ("claude", "usage_limit", "usage_limit", "usage limit"),
    ("claude", "billing", "billing", "no credit"),
    ("codex", "auth", "auth", "not a rate limit"),
    ("codex", "rate_limit", "rate_limit", "not a bad login"),
    ("codex", "usage_limit", "usage_limit", "usage limit"),
])
def test_cli_failures_become_sentences_that_tell_a_rate_limit_from_a_bad_login(
        demo_repo, tmp_path, fakes, which, mode, kind, words):
    fakes.scenario(mode=mode)
    engine = claude_engine(fakes, env=environ(ANTHROPIC_API_KEY=FAKE_KEY)) if which == "claude" else \
        codex_engine(fakes, env=environ(CODEX_API_KEY=FAKE_OPENAI))
    with pytest.raises(EngineError) as caught:
        solve(demo_repo, tmp_path, engine=engine)
    assert caught.value.kind == kind and words in caught.value.sentence
    assert FAKE_KEY not in caught.value.sentence


def test_a_429_reported_as_an_auth_error_is_called_a_rate_limit():
    # anthropics/claude-code-action#1614: "a 429, not a 401".
    failure = classify("claude-cli", texts=["Invalid API key · Please run /login"], retries=[{"error": "rate_limit",
                       "error_status": 429}], exit_code=1, route="plan-token")
    assert failure.kind == "rate_limit"


def test_a_missing_cli_is_said_plainly(demo_repo, tmp_path):
    engine = CliEngine(EngineConfig("claude-cli", binary=str(tmp_path / "no-such-claude")),
                       environ=environ(ANTHROPIC_API_KEY=FAKE_KEY))
    with pytest.raises(EngineError) as caught:
        solve(demo_repo, tmp_path, engine=engine)
    assert caught.value.kind == "not_installed" and "claude" in caught.value.sentence


def test_the_engine_records_no_credential(demo_repo, tmp_path, fakes):
    fakes.scenario()
    engine = claude_engine(fakes, env=environ(ANTHROPIC_API_KEY=FAKE_KEY), oauth_token=FAKE_TOKEN)
    solve(demo_repo, tmp_path, engine=engine)
    for path in Path(tmp_path / "run").rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert FAKE_KEY.encode() not in data and FAKE_TOKEN.encode() not in data, path
