"""Before a run starts: an open pull request that references the issue, or another assignee, stops it.

Fixtures: see tests/test_github_thread.py for where they come from. timeline_7.json
holds three cross-references as recorded: a closed issue, an open pull request in
another repository, and an open draft pull request (#12) in this one.
issue_8.json is assigned to a person, and timeline_8.json references open #13.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from fake_github import FakeGitHub

from issue_to_pr.github.api import GitHub, new_client
from issue_to_pr.github.preflight import blockers, open_pull_requests, skip_comment
from issue_to_pr.github.worker import Job, WorkerConfig, run_job
from issue_to_pr.store import RunStore

FIXTURES = Path(__file__).parent / "fixtures" / "github"
REPO = "geetam-test/durations"
BOT = "issue-to-pr[bot]"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_only_open_pull_requests_in_this_repository_count():
    prs = open_pull_requests(load("timeline_7.json"), REPO)
    assert [p["number"] for p in prs] == [12] and prs[0]["draft"] is True
    assert prs[0]["url"] == "https://github.com/geetam-test/durations/pull/12"


def test_an_open_pull_request_or_a_person_assigned_stops_the_run():
    [pr] = blockers(load("issue_7.json"), load("timeline_7.json"), REPO, BOT)
    assert pr.kind == "open-pull-request" and pr.refs == ("#12",)
    found = blockers(load("issue_8.json"), load("timeline_8.json"), REPO, BOT)
    assert [b.kind for b in found] == ["open-pull-request", "assignee"]
    assert found[1].sentence == "the issue is assigned to `maintainer-3`"


def test_a_closed_pull_request_or_the_bot_itself_assigned_does_not():
    timeline = copy.deepcopy(load("timeline_7.json"))
    for event in timeline:
        if event["event"] == "cross-referenced" and event["source"]["issue"]["number"] == 12:
            event["source"]["issue"]["state"] = "closed"
    assert blockers(load("issue_7.json"), timeline, REPO, BOT) == []
    issue = {**load("issue_8.json"), "assignees": [{"login": BOT, "type": "Bot"}]}
    assert blockers(issue, [], REPO, BOT) == []


def test_the_comment_names_no_one_and_quotes_no_title():
    text = skip_comment(blockers(load("issue_8.json"), load("timeline_8.json"), REPO, BOT), "agent:fix")
    assert text.startswith("issue-to-pr did not start a run on this issue, because an open pull request already references")
    assert "#13" in text and "`maintainer-3`" in text and "@" not in text
    assert "Accept upper-case units" not in text  # pull-request titles are anyone's text
    assert "close or merge the open pull request and unassign the issue, then add the `agent:fix` label again" in text


def test_the_timeline_is_read_page_by_page():
    events = [{"event": "commented", "id": i} for i in range(230)]
    fake = FakeGitHub(issue={"number": 7}, timeline=events)
    with new_client(fake.transport()) as client:
        got = GitHub("geetam-test", "durations", "t", client).timeline(7)
    assert len(got) == 230
    assert [c[1] for c in fake.calls] == ["/repos/geetam-test/durations/issues/7/timeline"] * 3


def test_a_blocked_job_comments_removes_the_label_records_a_skipped_run_and_clones_nothing(tmp_path):
    fake = FakeGitHub(issue={**load("issue_7.json")}, timeline=load("timeline_7.json"), clone_url="file:///nonexistent")
    cfg = WorkerConfig(db=tmp_path / "runs.sqlite3", transport=fake.transport(),
                       llm_factory=lambda spec: (_ for _ in ()).throw(AssertionError("no model may be built")))
    result = run_job(Job("geetam-test", "durations", 7, 42, trigger="label", requested_by="maintainer"), "ghs_test", cfg)
    assert result["status"] == "skipped" and result["blockers"][0]["refs"] == ["#12"]
    [comment] = fake.made("POST", "/issues/7/comments")
    assert comment["body"].startswith("issue-to-pr did not start a run")
    assert fake.made("DELETE", "/labels/agent:fix") and fake.made("POST", "/pulls") == []
    run = RunStore(cfg.db).run(result["run_id"])
    assert run["status"] == "skipped" and "#12" in run["reason"]
    assert json.loads(run["result_json"])["comment"] == comment["body"]


def test_a_skipped_run_reads_as_not_started_with_the_comment_it_posted(tmp_path):
    from fastapi.testclient import TestClient

    from issue_to_pr.viewer.app import create_viewer

    fake = FakeGitHub(issue={**load("issue_8.json")}, timeline=load("timeline_8.json"))
    cfg = WorkerConfig(db=tmp_path / "runs.sqlite3", transport=fake.transport())
    fake.issue["number"] = 8
    result = run_job(Job("geetam-test", "durations", 8, 42, trigger="label", requested_by="maintainer"), "ghs_test", cfg)
    client = TestClient(create_viewer(cfg.db))
    page = client.get(f"/runs/{result['run_id']}").text
    assert ">Not started<" in page and "because an open pull request already references this issue: #13" in page
    assert "posted this instead of starting a run" in page and "Comment draft" in page
    assert "not started" in client.get("/").text
