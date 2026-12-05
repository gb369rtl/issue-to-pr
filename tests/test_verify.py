"""The re-runnable verdict: the record in the pull request, and `issue-to-pr verify`.

A real Action run on the demo issue (scripted model, local sandbox, local remote, fake GitHub) opens a
pull request whose description carries the verdict record; verify then fetches a clean checkout of the
branch, rebuilds the sandbox from the base and re-runs the verdict, and says what matches.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys

import httpx
from action_support import ISSUE, KEY, TOKEN, head, label_event, make_remote
from conftest import git
from fake_github import FakeGitHub
from test_action_engines import local_solve
from test_agent_loop import FIX, REPRO, SUBMIT, TEST_ID
from test_watch import Ok

from issue_to_pr.attest import change_diff, parse, sha256, verify_branch, verify_pull_request, with_record
from issue_to_pr.github.action import ActionRun, Context, Inputs, Secrets
from issue_to_pr.llm import ScriptedLLM, Turn

REPOSITORY = "geetam-test/durations"
GOOD = [Turn(tool_calls=[("apply_patch", {"patch": REPRO})]), Turn(tool_calls=[("run_tests", {"selection": [TEST_ID]})]),
        Turn(tool_calls=[("apply_patch", {"patch": FIX})]), Turn(tool_calls=[("submit", SUBMIT)])]


def opened(tmp_path):
    """Run the Action for real (but the sandbox local) and return the remote and the pull request it opened."""
    remote = make_remote(tmp_path)
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())
    ctx = Context(repository=REPOSITORY, event_name="issues", event=label_event(), api_url="https://fake.invalid",
                  server_url="https://github.example.test", run_url="", workdir=tmp_path / "runner")
    run = ActionRun(ctx, Inputs(), Secrets(KEY, TOKEN), transport=fake.transport(), docker_probe=lambda: (True, "t"),
                    solve=local_solve(tmp_path), stream=io.StringIO(), make_anthropic=lambda k, u: Ok(),
                    make_llm=lambda client, model: ScriptedLLM(GOOD))
    result = run.run()
    assert result.status == "pull_request", result.reason
    [pr] = fake.made("POST", "/pulls")
    return remote, pr, tmp_path / "runner" / "artifact"


class PullRequest:
    """A fake GitHub that serves one pull request: its description, its head and where to clone it."""

    def __init__(self, remote, body, sha):
        self.remote, self.body, self.sha = remote, body, sha

    def transport(self):
        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path == f"/repos/{REPOSITORY}/pulls/99":
                return httpx.Response(200, json={"number": 99, "body": self.body, "head": {
                    "sha": self.sha, "ref": "issue-to-pr/issue-7", "repo": {"clone_url": self.remote.as_uri()}}})
            return httpx.Response(404, json={})
        return httpx.MockTransport(handle)


URL = f"https://github.com/{REPOSITORY}/pull/99"


def test_the_pull_request_carries_a_record_that_matches_its_commits(tmp_path):
    remote, pr, artifact = opened(tmp_path)
    record = parse(pr["body"])
    assert record is not None and record["head"] == head(remote, "issue-to-pr/issue-7")
    assert record["base"] == head(remote, "main")
    clone = tmp_path / "check"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    assert record["diff_sha256"] == sha256(change_diff(clone, record["base"], record["head"]))
    results = record["results"]
    assert results["passed"] is True and results["reproducing_test_before"] == "failed: AssertionError"
    assert results["reproducing_test_after"] == "passed" and results["new_failures"] == []
    assert record["reproducing_test"] == TEST_ID and record["test_command"] == "python -m pytest"
    assert "<details><summary>Verdict record" in pr["body"] and "issue-to-pr verify" in pr["body"]
    assert json.loads((artifact / "verdict.json").read_text())["head"] == record["head"]


def test_a_record_that_cannot_be_made_does_not_stop_the_pull_request(tmp_path):
    """By then the branch is pushed: the pull request is opened without a record, and the log says why."""
    from test_action import FakeSolve, act, verified_outcome

    remote = make_remote(tmp_path)
    fake = FakeGitHub(issue=ISSUE, clone_url=remote.as_uri())

    class NoSuchBase(FakeSolve):
        async def __call__(self, **kwargs):  # unlike FakeSolve: the base commit is one no repository has
            self.kwargs = kwargs
            return verified_outcome(kwargs["run_id"])

    from fake_anthropic import FakeAnthropic

    with FakeAnthropic(key=KEY) as api:
        result, log = act(tmp_path, fake, api=api, solve=NoSuchBase())
    assert result.status == "pull_request", (result.reason, log)
    assert "could not write the verdict record: RuntimeError" in log
    pr = fake.made("POST", "/pulls")[0]
    assert "issue-to-pr:verdict" not in pr["body"]


def test_verify_re_runs_the_recorded_verdict_and_it_matches(tmp_path):
    remote, pr, _ = opened(tmp_path)
    record = parse(pr["body"])
    out = io.StringIO()
    report = verify_pull_request(URL, sandbox="local", out=out,
                                 transport=PullRequest(remote, pr["body"], record["head"]).transport())
    assert report.matches and report.passed, report.text()
    assert report.text().startswith("Verified: the re-run matches the recorded verdict.")
    assert all(line.same for line in report.lines)


def test_an_edited_record_does_not_verify(tmp_path):
    remote, pr, _ = opened(tmp_path)
    record = parse(pr["body"])
    record["results"]["suite_passed"] = 99
    body = with_record(pr["body"], record)
    report = verify_pull_request(URL, sandbox="local", transport=PullRequest(remote, body, record["head"]).transport())
    assert not report.matches and report.passed
    [different] = [line for line in report.lines if not line.same]
    assert different.what == "suite, tests passing" and different.recorded == "99"
    assert "DIFFERENT  suite, tests passing: recorded 99" in report.text()


def test_a_commit_after_the_record_that_breaks_the_fix_is_caught(tmp_path):
    remote, pr, _ = opened(tmp_path)
    work = tmp_path / "later"
    subprocess.run(["git", "clone", "-q", "-b", "issue-to-pr/issue-7", str(remote), str(work)], check=True)
    path = work / "durations" / "__init__.py"
    path.write_text(path.read_text().replace("if secs or not parts:", "if not parts:"))
    git(work, "commit", "-qam", "undo the fix")
    git(work, "push", "-q", "origin", "issue-to-pr/issue-7")
    record = parse(pr["body"])
    new_head = head(remote, "issue-to-pr/issue-7")
    report = verify_pull_request(URL, sandbox="local", transport=PullRequest(remote, pr["body"], new_head).transport())
    assert not report.matches and not report.passed
    whats = {line.what for line in report.lines if not line.same}
    assert {"head commit", "change (SHA-256 of the diff from the base)", "verdict"} <= whats
    assert "commits after the recorded verdict" in report.text() and record["head"] != new_head


def test_verify_a_branch_without_a_record(tmp_path, demo_repo):
    git(demo_repo, "switch", "-q", "-c", "fix-seconds")
    subprocess.run(["git", "apply", "-"], cwd=demo_repo, input=(REPRO + FIX).encode(), check=True)
    git(demo_repo, "add", "-A")
    git(demo_repo, "commit", "-qm", "fix")
    report = verify_branch(demo_repo, branch="fix-seconds", base="main", reproducing_test=TEST_ID, sandbox="local")
    assert report.passed and report.now["reproducing_test_before"] == "failed: AssertionError"
    # Without the fix, only the test: the reproducing test still fails with the change.
    git(demo_repo, "switch", "-q", "-c", "test-only", "main")
    subprocess.run(["git", "apply", "-"], cwd=demo_repo, input=REPRO.encode(), check=True)
    git(demo_repo, "add", "-A")
    git(demo_repo, "commit", "-qm", "test only")
    bad = verify_branch(demo_repo, branch="test-only", base="main", reproducing_test=TEST_ID, sandbox="local")
    assert not bad.passed and "Only tests changed" in bad.text()


def test_the_verify_command_exits_by_the_result(tmp_path, demo_repo):
    git(demo_repo, "switch", "-q", "-c", "fix-seconds")
    subprocess.run(["git", "apply", "-"], cwd=demo_repo, input=(REPRO + FIX).encode(), check=True)
    git(demo_repo, "add", "-A")
    git(demo_repo, "commit", "-qm", "fix")
    done = subprocess.run([sys.executable, "-m", "issue_to_pr.cli", "verify", "--repo", str(demo_repo), "--branch",
                           "fix-seconds", "--reproducing-test", TEST_ID, "--sandbox", "local", "--json"],
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout)["passed"] is True
    missing = subprocess.run([sys.executable, "-m", "issue_to_pr.cli", "verify"], capture_output=True, text=True)
    assert missing.returncode == 2 and "pull request's URL" in missing.stderr
