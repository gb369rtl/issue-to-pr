"""The GitHub Action, in process and without Docker: what it does before and after the sandbox.

The sandbox, the agent and the verdict are the product's own and are tested end to end, through
the action's real entry point, in tests/test_action_e2e.py. Here `solve` is replaced where the
test is about the Action's side: the event, the inputs, the key, the comments, the branch and the
pull request, the workflow file, and that no secret is written anywhere.
"""

from __future__ import annotations

import dataclasses
import io
import json
import re
import subprocess
from pathlib import Path

import anthropic
import pytest
import yaml
from action_support import (
    ISSUE,
    KEY,
    REPOSITORY,
    RUN_URL,
    SERVER,
    TOKEN,
    assert_secret_nowhere,
    branches,
    head,
    label_event,
    make_remote,
    remote_text,
)
from conftest import DEMO
from fake_anthropic import FakeAnthropic
from fake_github import FakeGitHub
from test_agent_loop import FIX, REPRO, TEST_ID

from issue_to_pr.agent.runner import Budget, RunResult, Submission
from issue_to_pr.github import workflow as wf
from issue_to_pr.github.action import (
    ActionRun,
    Context,
    Inputs,
    Log,
    Redactor,
    Secrets,
    anthropic_sentence,
    check_key,
    detect_install_command,
    detect_python,
    detect_test_command,
    read_inputs,
    route,
    take_secrets,
    write_outputs,
)
from issue_to_pr.github.api import GitHub, new_client
from issue_to_pr.llm import Usage
from issue_to_pr.orchestrate import Outcome

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- harness


def verified_outcome(run_id: str, *, review: list | None = None, cost: float = 0.0123) -> Outcome:
    result = RunResult(
        run_id=run_id, status="resolved", reason="", attempts=1, tool_calls=4,
        usage=Usage(input_tokens=9000, output_tokens=800, cache_read_tokens=30000, cost_usd=cost),
        duration_s=30.0, files=[{"path": "durations/__init__.py", "added": 1, "removed": 1},
                                {"path": "tests/test_issue_seconds.py", "added": 5, "removed": 0}],
        submission=Submission(1, "Keep the seconds.", TEST_ID, "Keep seconds after minutes."),
    )
    check = {"passed": True, "stage": "suite", "reproducing_test": TEST_ID,
             "before": {"failed": [{"nodeid": TEST_ID, "exception": "AssertionError", "message": "assert '1m' == '1m30s'"}]},
             "suite_passed": 16, "baseline_failing": [], "flaky": [], "review": review or []}
    return Outcome(result, REPRO + FIX, None, "abcdef1234567890", [check])


class FakeSolve:
    """Stands in for the sandbox and the agent: records what it was asked, returns a prepared outcome."""

    def __init__(self, make=verified_outcome, error: BaseException | None = None):
        self.make, self.error, self.kwargs = make, error, None

    async def __call__(self, **kwargs):
        self.kwargs = kwargs
        if self.error is not None:
            raise self.error
        outcome = self.make(kwargs["run_id"])
        # The sandbox's base commit is the clone's HEAD; the verdict record hashes the change from it.
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=kwargs["repo"], capture_output=True, text=True)
        return dataclasses.replace(outcome, base_commit=done.stdout.strip()) if done.returncode == 0 else outcome


def context(tmp_path: Path, api_url: str = "http://127.0.0.1:9", event: dict | None = None,
            event_name: str = "issues") -> Context:
    return Context(repository=REPOSITORY, event_name=event_name, event=event or label_event(), api_url="https://fake.invalid",
                   server_url=SERVER, run_url=RUN_URL, workdir=tmp_path / "runner" / "issue-to-pr",
                   output_path=tmp_path / "output", summary_path=tmp_path / "summary.md", anthropic_url=api_url)


def act(tmp_path, fake, *, api=None, inputs=None, problems=None, secrets=None, solve=None,
        event=None, event_name="issues", docker=(True, "Docker Engine test")):
    inputs = inputs or Inputs()
    secrets = secrets or Secrets(KEY, TOKEN)
    stream = io.StringIO()
    ctx = context(tmp_path, api.url if api else "http://127.0.0.1:9", event, event_name)
    run = ActionRun(ctx, inputs, secrets, problems, transport=fake.transport(), docker_probe=lambda: docker,
                    solve=solve or FakeSolve(), stream=stream)
    result = run.run()
    write_outputs(ctx, result, run.redact)
    return result, stream.getvalue()


@pytest.fixture
def remote(tmp_path):
    return make_remote(tmp_path)


def comments(fake: FakeGitHub) -> list[str]:
    return [c["body"] for c in fake.made("POST", f"/issues/{ISSUE['number']}/comments")]


def no_secret_anywhere(tmp_path: Path, fake: FakeGitHub, log: str, api: FakeAnthropic | None = None, bare=None):
    """The key is in no log line, nothing sent to GitHub, no request body sent to Anthropic, no history and no file.
    The token is only ever in the Authorization header of the calls to GitHub."""
    bodies = [b.decode("utf-8", "replace") for b in fake.raw_bodies]
    to_anthropic = [r.body.decode("utf-8", "replace") for r in api.requests] if api else []
    anthropic_headers = [json.dumps(r.headers) for r in api.requests] if api else []
    history = [remote_text(bare)] if bare is not None else []
    assert_secret_nowhere(KEY, texts=[log, *bodies, *(json.dumps(h) for h in fake.headers), *to_anthropic, *history],
                          roots=[tmp_path])
    assert_secret_nowhere(TOKEN, texts=[log, *bodies, *to_anthropic, *anthropic_headers, *history], roots=[tmp_path])


# ---------------------------------------------------------------- the event and the inputs


def test_only_the_configured_label_on_an_issue_starts_a_run(tmp_path):
    assert route("issues", label_event(), "issue-to-pr") is None
    assert "not 'issue-to-pr'" in route("issues", label_event(label="bug"), "issue-to-pr")
    assert "issues" in route("issue_comment", label_event(), "issue-to-pr")
    assert "pull request" in route("issues", label_event(pull_request={"url": "x"}), "issue-to-pr")
    bot = label_event()
    bot["sender"]["type"] = "Bot"
    assert "bot" in route("issues", bot, "issue-to-pr")
    fake = FakeGitHub(issue=ISSUE)
    result, log = act(tmp_path, fake, event=label_event(label="bug"))
    assert result.status == "ignored" and result.exit_code == 0
    assert fake.calls == []  # nothing is read, nothing is said
    assert "Nothing to do" in log


def test_inputs_are_read_with_their_defaults_and_checked():
    inputs, problems = read_inputs({})
    assert problems == [] and inputs == Inputs()
    inputs, problems = read_inputs({"ITP_MODEL": "anthropic:claude-opus-5-5", "ITP_MAX_USD": "$1.5", "ITP_EFFORT": "LOW",
                                    "ITP_DRAFT": "false", "ITP_TEST_COMMAND": "  pytest -q  "})
    assert problems == [] and inputs.model == "claude-opus-5-5" and inputs.max_usd == 1.5 and inputs.effort == "low"
    assert inputs.draft is False and inputs.test_command == "pytest -q"
    _, problems = read_inputs({"ITP_MODEL": "gpt-9", "ITP_MAX_USD": "lots", "ITP_EFFORT": "huge", "ITP_ATTEMPTS": "40",
                               "ITP_LABEL": "it's", "ITP_PYTHON_VERSION": "two", "ITP_TEST_COMMAND": "a\nb"})
    text = " ".join(problems)
    for expected in ("`model`", "`max-usd`", "`effort`", "`attempts`", "`label`", "`python-version`", "`test-command`"):
        assert expected in text, expected


def test_bad_inputs_are_said_on_the_issue_and_nothing_runs(tmp_path):
    fake = FakeGitHub(issue=ISSUE)
    _, problems = read_inputs({"ITP_MODEL": "gpt-9", "ITP_MAX_USD": "lots"})
    solve = FakeSolve()
    result, _ = act(tmp_path, fake, problems=problems, solve=solve)
    assert result.status == "not_started" and result.exit_code == 1 and solve.kwargs is None
    [body] = comments(fake)
    assert body.startswith("issue-to-pr did not start on this issue: the `model` input is `gpt-9`")
    assert "`max-usd`" in body and RUN_URL in body and "label has been removed" in body
    assert fake.made("DELETE", "/labels/issue-to-pr")


def test_the_key_and_the_token_leave_the_environment_at_once():
    env = {"ITP_ANTHROPIC_API_KEY": f"  {KEY} ", "ANTHROPIC_API_KEY": "other", "ANTHROPIC_AUTH_TOKEN": "t",
           "ITP_GITHUB_TOKEN": TOKEN, "GITHUB_TOKEN": "other", "PATH": "/bin"}
    secrets = take_secrets(env)
    assert secrets.anthropic_key == KEY and secrets.github_token == TOKEN
    assert env == {"PATH": "/bin"}  # nothing the run starts can inherit either
    assert KEY not in repr(secrets) and TOKEN not in repr(secrets)
    assert take_secrets({"ANTHROPIC_API_KEY": "budget-gate"}).anthropic_key == "budget-gate"


def test_the_redactor_and_the_log_hide_secrets_and_switch_workflow_commands_off():
    import base64

    redact = Redactor(KEY, TOKEN)
    header = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert redact(f"a {KEY} b {TOKEN} c {header}") == "a *** b *** c ***"
    out = io.StringIO()
    log = Log(redact, out)
    log.line(f"key {KEY}")
    log.pause_commands()
    log.line("::set-output name=x::from an issue")  # inert while commands are off
    log.annotate("notice", f"done 100%\nwith {TOKEN}")
    lines = out.getvalue().splitlines()
    token = lines[1].removeprefix("::stop-commands::")
    assert lines[0] == "key ***" and len(token) == 32
    assert lines[3] == f"::{token}::" and lines[4] == "::notice title=issue-to-pr::done 100%25%0Awith ***"


# ---------------------------------------------------------------- the key


def test_the_key_is_checked_for_free_and_anthropics_errors_are_said_plainly():
    with FakeAnthropic(key=KEY) as api:
        good = anthropic.Anthropic(api_key=KEY, base_url=api.url, max_retries=0)
        assert check_key(good, "claude-haiku-5-5") is None
        assert [(r.method, r.path.split("?")[0]) for r in api.requests] == [("GET", "/v1/models")]
        assert "does not list `claude-fable-5-2`" in check_key(good, "claude-fable-5-2")
        wrong = anthropic.Anthropic(api_key="sk-ant-test-wrong", base_url=api.url, max_retries=0)
        assert check_key(wrong, "claude-haiku-5-5").startswith("Anthropic rejected the key in the `ANTHROPIC_API_KEY` secret (401")
        expected = {"credit": "no credit left", "rate": "rate-limiting this key (429)", "overloaded": "overloaded (529)",
                    "not_found": "does not offer `claude-haiku-5-5`", "auth": "rejected the key"}
        for kind, words in expected.items():
            api.messages_error = kind
            with pytest.raises(anthropic.APIStatusError) as err:
                good.messages.create(model="claude-haiku-5-5", max_tokens=10, messages=[{"role": "user", "content": "x"}])
            assert words in anthropic_sentence(err.value, "claude-haiku-5-5"), kind
    assert anthropic_sentence(ValueError("x")) is None


def test_an_invalid_key_gets_a_clear_comment_and_nothing_else_runs(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    solve = FakeSolve()
    with FakeAnthropic(key="sk-ant-test-the-real-one-is-different") as api:
        result, log = act(tmp_path, fake, api=api, solve=solve)
    assert result.status == "not_started" and result.exit_code == 1 and solve.kwargs is None
    [body] = comments(fake)
    assert body.startswith("issue-to-pr did not start on this issue: Anthropic rejected the key in the "
                           "`ANTHROPIC_API_KEY` secret (401: invalid x-api-key).")
    assert "https://console.anthropic.com/" in body
    assert [r.path.split("?")[0] for r in api.requests] == ["/v1/models"]  # no model call was made
    assert branches(remote) == ["main"]
    no_secret_anywhere(tmp_path, fake, log, api)


def test_no_key_at_all_is_said_on_the_issue(tmp_path):
    fake = FakeGitHub(issue=ISSUE)
    result, _ = act(tmp_path, fake, secrets=Secrets("", TOKEN))
    assert result.status == "not_started"
    assert "there is no Anthropic key" in comments(fake)[0] and "secrets.ANTHROPIC_API_KEY" in comments(fake)[0]


def test_a_runner_without_docker_is_said_on_the_issue(tmp_path):
    fake = FakeGitHub(issue=ISSUE)
    result, _ = act(tmp_path, fake, docker=(False, "no Docker daemon is reachable"))
    assert result.status == "not_started" and "the runner has no Docker" in comments(fake)[0]


# ---------------------------------------------------------------- before the run: someone already on it


def test_an_issue_assigned_to_someone_else_is_left_alone(tmp_path):
    fake = FakeGitHub(issue={**ISSUE, "assignees": [{"login": "colleague"}]})
    result, _ = act(tmp_path, fake)
    assert result.status == "skipped" and result.exit_code == 0
    assert "assigned to `colleague`" in comments(fake)[0] and fake.made("POST", "/pulls") == []


def test_an_issue_assigned_to_whoever_labelled_it_still_runs(tmp_path, remote):
    fake = FakeGitHub(issue={**ISSUE, "assignees": [{"login": "maintainer"}]}, clone_url=remote.as_uri())
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api)
    assert result.status == "pull_request"


# ---------------------------------------------------------------- the run, with the sandbox replaced


def test_a_verified_fix_becomes_a_pull_request_on_its_own_branch(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    solve = FakeSolve()
    main_before = head(remote, "main")
    with FakeAnthropic(key=KEY) as api:
        result, log = act(tmp_path, fake, api=api, solve=solve,
                          inputs=Inputs(model="claude-sonnet-5-5", effort="medium", max_usd=0.75))
    assert result.status == "pull_request" and result.exit_code == 0 and result.url.endswith("/pull/99")
    # What the sandbox was given: the detected test and install commands, the image, and a cap that stops early.
    assert solve.kwargs["test_cmd"] == "python -m pytest" and solve.kwargs["install_cmd"] == "pip install --no-cache-dir -e ."
    assert solve.kwargs["base_image"] == "python:3.14-slim-trixie" and solve.kwargs["effort"] == "medium"
    budget: Budget = solve.kwargs["budget"]
    assert budget.max_usd == 0.75 and budget.stop_before_cap is True
    assert solve.kwargs["llm"].spec == "anthropic:claude-sonnet-5-5"
    # One branch, for this issue; the default branch untouched.
    assert branches(remote) == ["issue-to-pr/issue-7", "main"] and head(remote, "main") == main_before
    author = remote_text(remote).split("\n", 1)[0]
    assert "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>" in author
    [pr] = fake.made("POST", "/pulls")
    assert pr["head"] == "issue-to-pr/issue-7" and pr["base"] == "main" and pr["draft"] is True
    body = pr["body"]
    for expected in ("a GitHub Action in this repository's own workflow", "**Runner's verdict: verified.**",
                     "**Tests run:** `python -m pytest` (found in the repository)", f"`{TEST_ID}`, then the whole suite",
                     ("**Cost on your Anthropic key:** $0.0123 for 39,000 input tokens, 30,000 of them read from the "
                      "cache and 800 output tokens · Claude Sonnet 5.5 (`claude-sonnet-5-5`), effort `medium` · cap $0.75"),
                     f"**Workflow run:** {RUN_URL}", "Fixes #7."):
        assert expected in body, expected
    start, end = comments(fake)
    assert start.startswith("issue-to-pr started on this issue.")
    assert "- Cost cap: $0.75 on your Anthropic key" in start and "`issue-to-pr/issue-7`" in start
    assert end.startswith("issue-to-pr opened a draft pull request with a verified fix: https://github.com/")
    assert fake.made("DELETE", "/labels/issue-to-pr")
    # The step's outputs, the job summary and the artifact.
    outputs = (tmp_path / "output").read_text()
    assert "status=pull_request\n" in outputs and "pull-request-url=https://github.com/geetam-test/durations/pull/99" in outputs
    assert "cost-usd=0.0123" in outputs
    assert "## issue-to-pr on #7: pull request" in (tmp_path / "summary.md").read_text()
    artifact = tmp_path / "runner" / "issue-to-pr" / "artifact"
    assert (artifact / "change.patch").read_text() == REPRO + FIX
    assert json.loads((artifact / "trajectory.jsonl").read_text().splitlines()[0])["model"] == "claude-sonnet-5-5"
    no_secret_anywhere(tmp_path, fake, log, api, remote)


def test_the_fix_is_never_pushed_to_the_default_branch(tmp_path):
    from issue_to_pr.github.worker import push_fix

    for branch, default in (("main", "main"), ("trunk", "trunk"), ("master", "trunk"), ("/", "main")):
        with pytest.raises(ValueError, match="never the default one"):
            push_fix(tmp_path, branch=branch, default_branch=default, patch=REPRO, message=["x"],
                     author=("a", "a@example.invalid"), env={})


def test_when_actions_may_not_open_pull_requests_the_issue_says_which_setting(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri(), pull_errors=[
        (403, {"message": "GitHub Actions is not permitted to create or approve pull requests.",
               "documentation_url": "https://docs.github.com/rest/pulls/pulls#create-a-pull-request", "status": "403"})])
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api)
    assert result.status == "branch_pushed" and result.exit_code == 1
    assert branches(remote) == ["issue-to-pr/issue-7", "main"]
    end = comments(fake)[-1]
    assert "GitHub Actions is not permitted to create or approve pull requests." in end
    assert "Allow GitHub Actions to create and approve pull requests" in end
    assert f"{SERVER}/{REPOSITORY}/compare/main...issue-to-pr/issue-7?expand=1" in end


def test_a_plan_without_draft_pull_requests_gets_an_ordinary_one(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri(), pull_errors=[
        (422, {"message": "Validation Failed", "errors": [
            {"resource": "PullRequest", "code": "custom", "message": "Draft pull requests are not supported in this repository."}]})])
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api)
    assert result.status == "pull_request"
    first, second = fake.made("POST", "/pulls")
    assert first["draft"] is True and second["draft"] is False
    assert "does not offer draft pull requests on this repository's plan" in comments(fake)[-1]


def test_a_fix_that_changes_existing_tests_is_opened_with_a_warning(tmp_path, remote):
    review = [{"test": "tests/test_durations.py::test_format", "path": "tests/test_durations.py", "edited": True,
               "lines": ["-    assert format_duration(90) == '1m'", "+    assert format_duration(90) == '1m30s'"],
               "original_fails": True, "failure": "AssertionError"}]
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    with FakeAnthropic(key=KEY) as api:
        act(tmp_path, fake, api=api, solve=FakeSolve(lambda rid: verified_outcome(rid, review=review)))
    [pr] = fake.made("POST", "/pulls")
    assert "**Runner's verdict: verified, needs review.**" in pr["body"] and "> [!WARNING]" in pr["body"]
    assert "careful review before merging" in comments(fake)[-1]


def test_an_anthropic_error_during_the_run_is_said_on_the_issue(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())

    async def solve(**kwargs):  # the real model adapter, against Anthropic's "credit balance is too low"
        from issue_to_pr.llm import UserMessage

        kwargs["llm"].complete(system="s", messages=[UserMessage("x")])

    with FakeAnthropic(key=KEY, messages_error="credit") as api:
        result, log = act(tmp_path, fake, api=api, solve=solve)
    assert result.status == "error" and result.exit_code == 1
    end = comments(fake)[-1]
    assert end.startswith("issue-to-pr stopped without a pull request: the Anthropic account behind the key has no "
                          "credit left")
    assert "settings/billing" in end and fake.made("POST", "/pulls") == []
    no_secret_anywhere(tmp_path, fake, log, api)


def test_a_repository_without_tests_is_told_why_nothing_runs(tmp_path):
    source = tmp_path / "src"
    (source / "pkg").mkdir(parents=True)
    (source / "pkg" / "__init__.py").write_text("def f():\n    return 1\n")
    (source / "README.md").write_text("no tests here\n")
    bare = make_remote(tmp_path, source)
    fake = FakeGitHub(issue=ISSUE, clone_url=bare.as_uri())
    solve = FakeSolve()
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api, solve=solve)
    assert result.status == "not_started" and solve.kwargs is None
    assert "there are no Python tests in the repository" in comments(fake)[0]


# ---------------------------------------------------------------- what it finds in the repository


def test_tests_install_and_python_are_found_in_the_repository(tmp_path):
    assert detect_test_command(DEMO) == ("python -m pytest", "found in the repository")
    assert detect_test_command(DEMO, "pytest -q tests/unit")[0] == "pytest -q tests/unit"
    assert detect_install_command(DEMO)[0] == "pip install --no-cache-dir -e ."
    assert detect_python(DEMO) == ("3.14", "the default")
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "requirements.txt").write_text("requests\n")
    (repo / "requirements-dev.txt").write_text("pytest\n")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "x"\nrequires-python = ">=3.10,<3.13"\n[project.optional-dependencies]\ntest = ["pytest"]\n'
        'docs = ["sphinx"]\n[dependency-groups]\ndev = ["ruff"]\n')
    install, _ = detect_install_command(repo)
    assert install == ("pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir -r requirements-dev.txt"
                       " && pip install --no-cache-dir -e '.[test,dev]' --group dev".replace("[test,dev]", "[test]"))
    assert detect_python(repo)[0] == "3.12"
    (repo / ".python-version").write_text("3.11.9\n")
    assert detect_python(repo) == ("3.11", "from .python-version")
    tools_only = tmp_path / "t"
    tools_only.mkdir()
    (tools_only / "pyproject.toml").write_text("[tool.black]\nline-length = 100\n")
    assert detect_install_command(tools_only)[0] == "true"  # nothing installable: pytest is in the image already
    assert detect_test_command(tools_only)[0] == ""


# ---------------------------------------------------------------- the workflow file and action.yml


def parse(text: str) -> dict:
    data = yaml.safe_load(text)
    # YAML 1.1 reads the key `on` as true; GitHub reads it as "on".
    if True in data:
        data["on"] = data.pop(True)
    return data


def test_the_default_workflow_is_valid_and_asks_only_for_the_documented_permissions():
    data = parse(wf.render())
    assert data["on"] == {"issues": {"types": ["labeled"]}}
    assert data["permissions"] == {"contents": "write", "pull-requests": "write", "issues": "write"} == wf.PERMISSIONS
    [job] = data["jobs"].values()
    assert "permissions" not in job  # nothing widens them for the job
    assert job["if"] == "github.event.label.name == 'issue-to-pr'" and job["runs-on"] == "ubuntu-latest"
    [step] = job["steps"]
    assert step["uses"] == "gb369rtl/issue-to-pr@main"
    assert step["with"] == {"anthropic-api-key": "${{ secrets.ANTHROPIC_API_KEY }}", "label": "issue-to-pr",
                            "model": "claude-haiku-5-5", "effort": "high", "max-usd": "0.50", "test-command": ""}
    inputs = parse((ROOT / "action.yml").read_text())["inputs"]
    assert set(step["with"]) <= set(inputs)
    assert re.findall(r"secrets\.\w+", wf.render()) == ["secrets.ANTHROPIC_API_KEY"]
    # The file in examples/ and the one shown in the README are the generator's default.
    assert (ROOT / "examples" / "workflows" / "issue-to-pr.yml").read_text() == wf.render()
    assert "```yaml\n" + wf.render() + "```\n" in (ROOT / "README.md").read_text()


@pytest.mark.parametrize("label,command", [
    ("agent:fix", "python -m pytest -k 'not slow' -q"),
    ("needs fix", 'pytest "tests/a b" -x # not a comment'),
    ("a/b.c_d-e", "it''s"),
    ("x", ""),
])
def test_values_with_quotes_colons_and_hashes_stay_in_their_place(label, command):
    data = parse(wf.render(wf.WorkflowValues(label=label, test_command=command, max_usd="1.5", model="claude-opus-5-5",
                                             effort="xhigh")))
    [job] = data["jobs"].values()
    assert job["if"] == f"github.event.label.name == '{label}'"
    assert job["steps"][0]["with"]["label"] == label and job["steps"][0]["with"]["test-command"] == command
    assert job["steps"][0]["with"]["max-usd"] == "1.50" and data["permissions"] == wf.PERMISSIONS


@pytest.mark.parametrize("field,value", [
    ("label", "it's"), ("label", "fix: now"), ("label", "x #y"), ("label", "a" * 51), ("label", "-x"), ("label", "x\ny"),
    ("max_usd", "0.125"), ("max_usd", "100"), ("max_usd", "0"), ("max_usd", "abc"), ("test_command", "a\nb"),
    ("model", "claude-fable-5-2"), ("effort", "extreme"), ("ref", "main; rm -rf /"),
])
def test_values_that_could_escape_are_refused(field, value):
    values = wf.WorkflowValues(**{field: value})
    assert field in wf.problems(values)
    with pytest.raises(ValueError):
        wf.render(values)


def test_action_yml_passes_every_input_through_env_and_never_into_the_script():
    action = parse((ROOT / "action.yml").read_text())
    declared = set(action["inputs"])
    text = (ROOT / "action.yml").read_text()
    assert set(re.findall(r"inputs\.([a-z_-]+)", text)) <= declared
    # Not required since CLI engines (claude-cli, codex-cli) need no Anthropic key; the default engine, api,
    # still refuses to start without one (test_no_key_at_all_is_said_on_the_issue).
    assert action["inputs"]["anthropic-api-key"]["required"] is False
    assert action["inputs"]["engine"]["default"] == "api"
    assert action["inputs"]["model"]["default"] == "claude-haiku-5-5" and action["inputs"]["max-usd"]["default"] == "0.50"
    steps = action["runs"]["steps"]
    [run] = [s for s in steps if s.get("id") == "run"]
    assert "${{" not in run["run"]
    read = set(re.findall(r'"(ITP_[A-Z_]+)"', (ROOT / "src/issue_to_pr/github/action.py").read_text()))
    assert read == {k for k in run["env"] if k.startswith("ITP_")}
    assert [s["uses"] for s in steps if "uses" in s] == ["astral-sh/setup-uv@v10.4.0", "actions/upload-artifact@v7"]
    assert set(action["outputs"]) == {"status", "pull-request-url", "cost-usd", "run-id"}


def test_the_cli_prints_the_workflow(capsys):
    from issue_to_pr.cli import main

    assert main(["workflow", "--label", "agent:fix", "--model", "claude-sonnet-5-5"]) == 0
    assert "label: 'agent:fix'" in capsys.readouterr().out
    assert main(["workflow", "--label", "it's"]) == 2


def test_the_github_client_redacts_what_it_sends():
    fake = FakeGitHub(issue=ISSUE)
    with new_client(fake.transport()) as client:
        GitHub("geetam-test", "durations", TOKEN, client, redact=Redactor(KEY)).comment(7, f"oops {KEY}")
    assert fake.made("POST", "/issues/7/comments") == [{"body": "oops ***"}]
