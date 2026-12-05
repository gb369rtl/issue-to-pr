"""The GitHub Action end to end, as a runner runs it.

The action's real entry point runs as a separate process with the environment GitHub gives a
step (GITHUB_EVENT_PATH, GITHUB_OUTPUT, RUNNER_TEMP, ...) and the inputs action.yml passes,
against a local bare repository as the remote, a fake GitHub API and a fake Anthropic API over
HTTP. The sandbox, the agent loop over MCP and the verdict in a fresh container are the real
ones, so these need Docker. The first test runs action.yml's own step script with bash, so the
glue (uv sync into the runner's temp folder, then `issue-to-pr action`) is tested too.

Every test then looks for the key (a fake `sk-ant-test-...`) and the token everywhere a leak
could land: the process's output, the step outputs and job summary, every file under the
runner's temp folder (the run database, the artifact), every request sent to GitHub and every
request body sent to Anthropic, the remote's history, and the sandbox images' build history.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from action_support import (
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
from fake_anthropic import FakeAnthropic
from fake_github import FakeGitHub
from test_action import ISSUE
from test_agent_loop import FIX, REPRO, SUBMIT, TEST_ID

from issue_to_pr.sandbox.docker import docker_available

pytestmark = [pytest.mark.docker, pytest.mark.skipif(not docker_available(), reason="Docker is not running")]

ROOT = Path(__file__).resolve().parents[1]
ACTION = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
STEP = next(s for s in ACTION["runs"]["steps"] if s.get("id") == "run")

# Changes a line in the right function without fixing anything: the reproducing test still fails.
WRONG_FIX = """\
--- a/durations/__init__.py
+++ b/durations/__init__.py
@@ -36,4 +36,4 @@ def format_duration(seconds: int) -> str:
         parts.append(f"{minutes}m")
-    if not parts:
+    if not parts:  # only when nothing else was added
         parts.append(f"{secs}s")
     return "".join(parts)
"""


@dataclass
class Ran:
    code: int
    out: str
    outputs: dict[str, str]
    summary: str
    runner_temp: Path


def step_env(inputs: dict[str, str], runner_temp: Path) -> dict[str, str]:
    """The step's env block from action.yml, with ${{ inputs.* }} and ${{ runner.temp }} filled as the runner would."""
    values = {name: str(spec.get("default", "")) for name, spec in ACTION["inputs"].items()}
    values.update(inputs)

    def fill(text: str) -> str:
        text = re.sub(r"\$\{\{\s*inputs\.([a-z-]+)\s*\}\}", lambda m: values[m.group(1)], text)
        return re.sub(r"\$\{\{\s*runner\.temp\s*\}\}", str(runner_temp), text)

    return {k: fill(str(v)) for k, v in STEP["env"].items()}


def run_action(tmp_path: Path, gh_url: str, api_url: str, *, via_action_yml: bool = False, key: str = KEY,
               issue: dict | None = None, **inputs: str) -> Ran:
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir(exist_ok=True)
    event = tmp_path / "event.json"
    event.write_text(json.dumps(label_event(**(issue or {}))), encoding="utf-8")
    output, summary = tmp_path / "github-output", tmp_path / "step-summary.md"
    env = {
        "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", str(tmp_path)), "LANG": "C.UTF-8",
        "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "issues", "GITHUB_EVENT_PATH": str(event),
        "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_API_URL": gh_url, "GITHUB_SERVER_URL": SERVER, "GITHUB_RUN_ID": "4242",
        "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary), "RUNNER_TEMP": str(runner_temp),
        "GITHUB_ACTION_PATH": str(ROOT), "ANTHROPIC_BASE_URL": api_url,
        **{k: os.environ[k] for k in ("DOCKER_HOST", "DOCKER_CONFIG", "UV_CACHE_DIR", "XDG_CACHE_HOME") if k in os.environ},
        **step_env({"anthropic-api-key": key, "github-token": TOKEN, **inputs}, runner_temp),
    }
    if via_action_yml:
        command = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", STEP["run"]]
    else:
        command = [sys.executable, "-m", "issue_to_pr.github.action"]
    done = subprocess.run(command, env=env, cwd=tmp_path, capture_output=True, text=True, timeout=1800, check=False)
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}
    return Ran(done.returncode, done.stdout + done.stderr, outputs, summary.read_text() if summary.exists() else "",
               runner_temp)


def docker_history() -> str:
    """Build history and settings of the sandbox images built for this repository."""
    ids = subprocess.run(["docker", "image", "ls", "--filter", "reference=itp-geetam-test-durations", "-q"],
                         capture_output=True, text=True, check=False).stdout.split()
    text = ""
    for image in dict.fromkeys(ids):
        text += subprocess.run(["docker", "history", "--no-trunc", image], capture_output=True, text=True, check=False).stdout
        text += subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, check=False).stdout
    return text


def assert_no_leak(ran: Ran, fake: FakeGitHub, api: FakeAnthropic, bare: Path) -> None:
    to_github = [b.decode("utf-8", "replace") for b in fake.raw_bodies]
    to_anthropic = [r.body.decode("utf-8", "replace") for r in api.requests]
    common = [ran.out, json.dumps(ran.outputs), ran.summary, *to_github, *to_anthropic, remote_text(bare), docker_history()]
    assert_secret_nowhere(KEY, texts=[*common, *(json.dumps(h) for h in fake.headers)], roots=[ran.runner_temp])
    assert_secret_nowhere(TOKEN, texts=[*common, *(json.dumps(r.headers) for r in api.requests)], roots=[ran.runner_temp])
    # The key went to Anthropic only, in its header; the token to GitHub only, in its header.
    assert all(KEY in (r.headers.get("authorization", "") + r.headers.get("x-api-key", "")) for r in api.requests)
    assert all(h.get("authorization") == f"Bearer {TOKEN}" for h in fake.headers)


def comments(fake: FakeGitHub) -> list[str]:
    return [c["body"] for c in fake.made("POST", "/issues/7/comments")]


@pytest.fixture
def remote(tmp_path):
    return make_remote(tmp_path)


def test_a_labelled_issue_becomes_a_pull_request_with_the_runners_verdict(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    turns = [[("apply_patch", {"patch": REPRO})], [("apply_patch", {"patch": FIX})], [("submit", SUBMIT)]]
    main_before = head(remote, "main")
    with fake.serve() as gh_url, FakeAnthropic(key=KEY, turns=turns) as api:
        ran = run_action(tmp_path, gh_url, api.url, via_action_yml=True)
    assert ran.code == 0, ran.out[-3000:]
    # The order of things: the key checked for free, then three model calls.
    assert [(r.method, r.path.split("?")[0]) for r in api.requests] == [("GET", "/v1/models")] + [("POST", "/v1/messages")] * 3
    assert json.loads(api.messages()[0].body)["model"] == "claude-haiku-5-5"
    assert json.loads(api.messages()[0].body)["output_config"]["effort"] == "high"
    # One branch for the issue, holding exactly the verified change; the default branch untouched.
    assert branches(remote) == ["issue-to-pr/issue-7", "main"] and head(remote, "main") == main_before
    changed = subprocess.run(["git", "--git-dir", str(remote), "diff", "--name-only", "main", "issue-to-pr/issue-7"],
                             capture_output=True, text=True, check=True).stdout.split()
    assert sorted(changed) == ["durations/__init__.py", "tests/test_issue_seconds.py"]
    # The pull request carries the verdict, the tests, the cost on the user's key and the model.
    [pr] = fake.made("POST", "/pulls")
    assert pr["head"] == "issue-to-pr/issue-7" and pr["base"] == "main" and pr["draft"] is True
    body = pr["body"]
    for expected in ("**Runner's verdict: verified.**", f"`{TEST_ID}` failed before the change with `AssertionError`",
                     "**Tests run:** `python -m pytest` (found in the repository)", "**Cost on your Anthropic key:** $0.",
                     "Claude Haiku 5.5 (`claude-haiku-5-5`), effort `high` · cap $0.50", f"**Workflow run:** {RUN_URL}",
                     "| `durations/__init__.py` | 1 | 1 |"):
        assert expected in body, expected
    start, end = comments(fake)
    assert start.startswith("issue-to-pr started on this issue.") and "`python -m pytest` (found in the repository), with Python 3.14" in start
    assert end.startswith("issue-to-pr opened a draft pull request with a verified fix: https://github.com/geetam-test/durations/pull/99")
    assert fake.made("DELETE", "/labels/issue-to-pr")
    assert ran.outputs["status"] == "pull_request" and ran.outputs["pull-request-url"].endswith("/pull/99")
    assert float(ran.outputs["cost-usd"]) > 0 and "## issue-to-pr on #7: pull request" in ran.summary
    artifact = ran.runner_temp / "issue-to-pr" / "artifact"
    assert {p.name for p in artifact.iterdir()} == {"trajectory.jsonl", "change.patch", "summary.md", "verdict.json"}
    record = json.loads((artifact / "verdict.json").read_text(encoding="utf-8"))
    assert record["results"]["passed"] is True and record["base"] != record["head"] and len(record["diff_sha256"]) == 64
    # Untrusted text cannot run workflow commands: they are off while the run prints, on again for the result.
    assert "::stop-commands::" in ran.out and "::notice title=issue-to-pr::Opened https://github.com/" in ran.out
    assert_no_leak(ran, fake, api, remote)


def test_a_fix_that_fails_the_tests_opens_no_pull_request_and_says_why(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    turns = [[("apply_patch", {"patch": REPRO})], [("apply_patch", {"patch": WRONG_FIX})], [("submit", SUBMIT)]]
    with fake.serve() as gh_url, FakeAnthropic(key=KEY, turns=turns) as api:
        ran = run_action(tmp_path, gh_url, api.url, attempts="1")
    assert ran.code == 0, ran.out[-3000:]
    assert fake.made("POST", "/pulls") == [] and branches(remote) == ["main"]
    end = comments(fake)[-1]
    assert end.startswith("issue-to-pr stopped without a pull request: the tests did not pass with its fix.")
    assert f"The reproducing test {TEST_ID} still fails after the fix." in end
    assert "No pull request was opened. The `issue-to-pr` label has been removed." in end
    assert ran.outputs["status"] == "commented"
    assert_no_leak(ran, fake, api, remote)


def test_the_cost_cap_stops_the_run_before_it_is_passed(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    # Each call costs $0.3001 at Claude Haiku 5.5's prices: a second one would pass the $0.50 cap.
    turns = [[("list_dir", {"path": "."})]] * 3
    usage = [{"input_tokens": 1000, "output_tokens": 600_000}] * 3
    with fake.serve() as gh_url, FakeAnthropic(key=KEY, turns=turns, usage=usage) as api:
        ran = run_action(tmp_path, gh_url, api.url)
    assert ran.code == 0, ran.out[-3000:]
    assert len(api.messages()) == 1
    end = comments(fake)[-1]
    assert end.startswith("issue-to-pr stopped without a pull request: it reached the cost cap of $0.50 before it had "
                          "a verified fix.")
    assert "Cost on your Anthropic key: $0.3001" in end
    assert ran.outputs["cost-usd"] == "0.3001" and fake.made("POST", "/pulls") == []
    assert_no_leak(ran, fake, api, remote)


def test_an_issue_it_cannot_reproduce_gets_a_comment_saying_so(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    turns = [[("give_up", {"reason": "format_duration(90) already returns 1m30s here.", "could_reproduce": False})]]
    with fake.serve() as gh_url, FakeAnthropic(key=KEY, turns=turns) as api:
        ran = run_action(tmp_path, gh_url, api.url)
    assert ran.code == 0, ran.out[-3000:]
    end = comments(fake)[-1]
    assert end.startswith("issue-to-pr stopped without a pull request: it could not reproduce the issue with a failing test.")
    assert "format_duration(90) already returns 1m30s here." in end and fake.made("POST", "/pulls") == []
    assert_no_leak(ran, fake, api, remote)


def test_an_account_with_no_credit_is_told_plainly_mid_run(tmp_path, remote):
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    with fake.serve() as gh_url, FakeAnthropic(key=KEY, messages_error="credit") as api:
        ran = run_action(tmp_path, gh_url, api.url)
    assert ran.code == 1
    start, end = comments(fake)
    assert start.startswith("issue-to-pr started on this issue.")
    assert end.startswith("issue-to-pr stopped without a pull request: the Anthropic account behind the key has no "
                          "credit left")
    assert ran.outputs["status"] == "error" and branches(remote) == ["main"]
    assert "Traceback" not in ran.out  # a sentence, not a stack trace
    assert_no_leak(ran, fake, api, remote)
