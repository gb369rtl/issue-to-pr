"""The GitHub Action with a CLI engine: `engine: claude-cli` or `codex-cli`.

The real engine runs the fake CLI (tests/fake_cli.py) through the real gateway and hub, on the
local sandbox, with the real verifier; GitHub is faked and the remote is a local bare repository.
The Docker path of the Action is the same code with a DockerSandbox (tests/test_action_e2e.py).
"""

from __future__ import annotations

import dataclasses
import io
import os
import subprocess
from pathlib import Path

import yaml
from action_support import ISSUE, KEY, TOKEN, assert_secret_nowhere, branches, label_event, make_remote, remote_text
from fake_github import FakeGitHub
from test_action import FakeSolve, comments, context
from test_engines import CALLS, FAKE_OPENAI, FAKE_TOKEN, environ, fakes  # noqa: F401 - fakes is a fixture

from issue_to_pr.engines import CliEngine
from issue_to_pr.github.action import ActionRun, Inputs, Secrets, read_inputs, take_secrets, write_outputs
from issue_to_pr.orchestrate import solve_issue
from issue_to_pr.sandbox.local import LocalSandbox

ROOT = Path(__file__).resolve().parents[1]


def local_solve(tmp_path: Path):
    """The real solve_issue, on the local sandbox instead of Docker."""

    async def solve(**kwargs):
        scratch = tmp_path / "scratch"
        scratch.mkdir(exist_ok=True)
        sandbox = LocalSandbox(repo=kwargs["repo"], name="demo", scratch=scratch)
        for unused in ("test_cmd", "install_cmd", "base_image"):
            kwargs.pop(unused, None)
        return await solve_issue(sandbox=sandbox, **kwargs)

    return solve


def act(tmp_path, fake, fakes, *, inputs, secrets, solve=None, cli="claude"):
    stream = io.StringIO()
    ctx = context(tmp_path)
    binary = fakes.claude if cli == "claude" else fakes.codex
    run = ActionRun(ctx, inputs, secrets, transport=fake.transport(), docker_probe=lambda: (True, "test"),
                    solve=solve or FakeSolve(), stream=stream,
                    make_engine=lambda config: CliEngine(dataclasses.replace(config, binary=binary), environ=environ()))
    result = run.run()
    write_outputs(ctx, result, run.redact)
    return result, stream.getvalue(), run


def test_the_engine_inputs_are_read_and_checked():
    inputs, problems = read_inputs({"ITP_ENGINE": "claude-cli"})
    assert problems == [] and inputs.engine == "claude-cli" and inputs.cli_model == "claude-haiku-5-5"
    inputs, problems = read_inputs({"ITP_ENGINE": "codex-cli"})
    assert problems == [] and inputs.cli_model == ""  # a Claude model is not given to codex
    inputs, problems = read_inputs({"ITP_ENGINE": "codex-cli", "ITP_MODEL": "gpt-5.5-codex"})
    assert problems == [] and inputs.cli_model == "gpt-5.5-codex"
    _, problems = read_inputs({"ITP_ENGINE": "copilot"})
    assert "`engine`" in problems[0]
    # The default is the API engine: workflows written before engines existed keep working.
    assert read_inputs({})[0].engine == "api"


def test_the_token_and_the_openai_key_leave_the_environment_at_once():
    env = {"ITP_CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN, "CLAUDE_CODE_OAUTH_TOKEN": "x", "ITP_OPENAI_API_KEY": FAKE_OPENAI,
           "OPENAI_API_KEY": "y", "CODEX_API_KEY": "z", "ITP_GITHUB_TOKEN": TOKEN, "GH_TOKEN": "w", "PATH": "/bin"}
    secrets = take_secrets(env)
    assert secrets.claude_oauth_token == FAKE_TOKEN and secrets.openai_key == FAKE_OPENAI
    assert env == {"PATH": "/bin"}
    assert FAKE_TOKEN not in repr(secrets) and FAKE_OPENAI not in repr(secrets)


def test_a_claude_cli_run_with_the_users_own_token_opens_the_pull_request(tmp_path, fakes):
    fakes.scenario()
    remote = make_remote(tmp_path)
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    result, log, run = act(tmp_path, fake, fakes, inputs=Inputs(engine="claude-cli"),
                           secrets=Secrets("", TOKEN, claude_oauth_token=FAKE_TOKEN), solve=local_solve(tmp_path))

    assert result.status == "pull_request", (result.reason, log)
    assert branches(remote) == ["issue-to-pr/issue-7", "main"]
    start, end = comments(fake)
    # Which way it bills is said before the run starts, on the issue and in the log.
    assert "- Engine: `claude-cli`" in start and "claude setup-token" in start and "no API charges" in start
    assert "Engine claude-cli: This run uses your Claude plan" in log
    assert "Cost cap" not in start and "no dollar cap" in start
    [pr] = fake.made("POST", "/pulls")
    assert "**Runner's verdict: verified.**" in pr["body"] and "**Billed to your plan:**" in pr["body"]
    assert "model `claude-cli:claude-haiku-5-5`" in pr["body"]
    # The CLI got the token and nothing else; the token is nowhere it could leak.
    (cli,) = fakes.runs()
    assert cli["env"]["CLAUDE_CODE_OAUTH_TOKEN"] and not cli["env"]["ANTHROPIC_API_KEY"]
    assert not cli["env"]["GITHUB_TOKEN"] and not cli["env"]["ITP_GITHUB_TOKEN"]
    assert cli["argv"][cli["argv"].index("--model") + 1] == "claude-haiku-5-5"
    bodies = [b.decode("utf-8", "replace") for b in fake.raw_bodies]
    assert_secret_nowhere(FAKE_TOKEN, texts=[log, *bodies, remote_text(remote)], roots=[tmp_path / "runner"])
    assert_secret_nowhere(FAKE_TOKEN, roots=[tmp_path / "scratch"])
    assert (tmp_path / "output").read_text().count("status=pull_request") == 1


def test_a_codex_cli_run_needs_an_openai_key_in_ci(tmp_path, fakes):
    fake = FakeGitHub(issue=ISSUE)
    solve = FakeSolve()
    result, _, _ = act(tmp_path, fake, fakes, inputs=Inputs(engine="codex-cli"), secrets=Secrets("", TOKEN),
                       solve=solve, cli="codex")
    assert result.status == "not_started" and solve.kwargs is None
    [body] = comments(fake)
    assert "Do not use this workflow for public or open-source repositories" in body and "`openai-api-key`" in body
    assert fakes.runs() == []  # not even `codex login status`: in CI a sign-in is never used


def test_a_codex_cli_run_with_an_api_key_bills_it_and_says_so(tmp_path, fakes):
    fake = FakeGitHub(issue=ISSUE, clone_url=make_remote(tmp_path).as_uri())
    solve = FakeSolve()
    result, log, _ = act(tmp_path, fake, fakes, inputs=Inputs(engine="codex-cli"),
                         secrets=Secrets("", TOKEN, openai_key=FAKE_OPENAI), solve=solve, cli="codex")
    assert result.status == "pull_request"
    engine = solve.kwargs["engine"]
    assert engine.config.name == "codex-cli" and engine.billing.route == "api" and solve.kwargs["llm"] is None
    assert "bills your OpenAI API account" in comments(fake)[0]
    assert FAKE_OPENAI not in log


def test_claude_cli_with_no_credential_is_told_which_inputs_to_set(tmp_path, fakes):
    fake = FakeGitHub(issue=ISSUE)
    result, _, _ = act(tmp_path, fake, fakes, inputs=Inputs(engine="claude-cli"), secrets=Secrets("", TOKEN))
    assert result.status == "not_started"
    assert "claude_code_oauth_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}" in comments(fake)[0]


def test_a_run_stopped_for_a_built_in_tool_opens_nothing_and_says_why(tmp_path, fakes):
    fakes.scenario(mode="builtin")
    remote = make_remote(tmp_path)
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    result, log, _ = act(tmp_path, fake, fakes, inputs=Inputs(engine="claude-cli"),
                         secrets=Secrets("", TOKEN, claude_oauth_token=FAKE_TOKEN), solve=local_solve(tmp_path))
    assert result.status == "commented" and fake.made("POST", "/pulls") == []
    assert branches(remote) == ["main"]
    end = comments(fake)[-1]
    assert "the engine tried to act outside issue-to-pr's sandboxed tools" in end


def test_a_plan_usage_limit_is_said_plainly_on_the_issue(tmp_path, fakes):
    fakes.scenario(mode="usage_limit")
    fake = FakeGitHub(issue=ISSUE, clone_url=make_remote(tmp_path).as_uri())
    result, _, _ = act(tmp_path, fake, fakes, inputs=Inputs(engine="claude-cli"),
                       secrets=Secrets("", TOKEN, claude_oauth_token=FAKE_TOKEN), solve=local_solve(tmp_path))
    assert result.status == "error"
    end = comments(fake)[-1]
    assert "usage limit is reached" in end and "not a login problem" in end


def test_the_install_step_installs_the_official_cli_only_when_missing(tmp_path):
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    step = next(s for s in action["runs"]["steps"] if s.get("name") == "Install the official CLI for the engine")
    assert "inputs.engine == 'claude-cli'" in step["if"] and "${{" not in step["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "npm-calls"
    (bin_dir / "npm").write_text(f"#!/bin/sh\necho \"$@\" >> {calls}\n")
    (bin_dir / "npm").chmod(0o755)

    def run(engine, version="latest", with_cli=False):
        if with_cli:
            (bin_dir / "claude").write_text("#!/bin/sh\nexit 0\n")
            (bin_dir / "claude").chmod(0o755)
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "ITP_ENGINE": engine, "ITP_CLI_VERSION": version}
        return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)

    assert run("claude-cli").returncode == 0
    assert run("codex-cli", "0.172.0").returncode == 0
    assert calls.read_text().splitlines() == [
        "install --global --no-fund --no-audit @anthropic-ai/claude-code@latest",
        "install --global --no-fund --no-audit @openai/codex@0.172.0",
    ]
    done = run("claude-cli", with_cli=True)
    assert done.returncode == 0 and "Using the claude already on this runner" in done.stdout
    assert run("claude-cli", "1; curl evil").returncode == 1
    assert len(calls.read_text().splitlines()) == 2


def test_workflows_written_before_engines_still_work(tmp_path):
    """`@main` users: the old inputs alone, with no engine, still run the API engine on their key."""
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    assert action["inputs"]["engine"]["default"] == "api"
    assert not action["inputs"]["anthropic-api-key"].get("required")
    old = {"ITP_ANTHROPIC_API_KEY": KEY, "ITP_LABEL": "issue-to-pr", "ITP_MODEL": "claude-haiku-5-5",
           "ITP_MAX_USD": "0.50", "ITP_EFFORT": "high", "ITP_TEST_COMMAND": ""}
    inputs, problems = read_inputs(old)
    assert problems == [] and inputs.engine == "api"
    assert os.environ.get("ITP_ENGINE") is None
