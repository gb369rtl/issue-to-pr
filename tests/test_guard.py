"""The cost and plan-usage guard: a monthly dollar cap for API billing, a daily run cap for plans, and a
watcher that backs off when a plan's usage limit or a rate limit is reached.

In the Action the ledger is the repository's own record: each run's end comment carries a hidden
marker with its engine, billing and cost, and only markers in comments by the workflow's bot count.
In watch mode it is a small JSON file beside the state file, shared by every repository watched on
the machine, since it is one person's money and one person's plan.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime

from action_support import ISSUE, KEY, TOKEN, make_remote
from fake_anthropic import FakeAnthropic
from fake_github import FakeGitHub
from fake_github_repo import FakeRepo
from test_action import FakeSolve, act, verified_outcome
from test_engines import FAKE_TOKEN, environ, fakes  # noqa: F401 - fakes is a fixture

from issue_to_pr.agent.runner import Budget
from issue_to_pr.github.action import BOT_LOGIN, Inputs, Secrets, read_inputs
from issue_to_pr.ledger import CommentLedger, Entry, FileLedger, Guard, marker, parse_markers

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def bot_comment(usd: float | None, billing: str = "api", at: str = "2026-12-03T10:00:00Z", login: str = BOT_LOGIN):
    entry = Entry(at=at, repository="geetam-test/durations", issue=3, engine="api", billing=billing, usd=usd)
    return {"user": {"login": login}, "body": f"issue-to-pr opened ...\n\n{marker(entry)}", "created_at": at}


def test_a_marker_reads_back_and_is_invisible_markdown():
    entry = Entry(at="2026-12-01T10:00:00Z", repository="o/r", issue=7, engine="claude-cli", billing="plan", usd=None)
    text = f"Some comment.\n\n{marker(entry)}"
    assert marker(entry).startswith("<!-- issue-to-pr:run ") and marker(entry).endswith(" -->")
    assert parse_markers(text) == [entry]
    assert parse_markers("<!-- issue-to-pr:run {not json} -->") == []


def test_the_comment_ledger_counts_only_the_bots_own_markers_this_month():
    fake = FakeGitHub(issue=ISSUE)
    fake.repo_comments = [
        bot_comment(0.40), bot_comment(0.25, at="2026-12-10T09:00:00Z"),
        bot_comment(5.00, login="drive-by"),  # a forged marker in a stranger's comment
        bot_comment(None, billing="plan", at="2026-12-15T08:00:00Z"),
        bot_comment(None, billing="plan", at="2026-12-14T08:00:00Z"),
    ]
    from issue_to_pr.github.api import GitHub, new_client

    with new_client(fake.transport()) as client:
        ledger = CommentLedger(GitHub("geetam-test", "durations", TOKEN, client), BOT_LOGIN)
        entries = ledger.entries(datetime(2026, 12, 1, tzinfo=UTC))
    guard = Guard(max_usd_month=1.0, max_plan_runs_day=10)
    assert round(guard.spent_this_month(entries, NOW), 2) == 0.65
    assert guard.plan_runs_today(entries, NOW) == 1
    assert [c[0] for c in fake.calls if c[1].endswith("/issues/comments")] == ["GET"]


def test_the_guard_lowers_the_per_run_cap_to_what_is_left_this_month():
    guard = Guard(max_usd_month=1.0, max_plan_runs_day=10)
    entries = [Entry("2026-12-02T00:00:00Z", "o/r", 1, "api", "api", 0.95)]
    ok = guard.check(entries, billing="api", per_run_usd=0.50, now=NOW)
    assert ok.allowed and round(ok.per_run_usd, 2) == 0.05 and "$0.95 of $1.00" in ok.summary
    full = guard.check([*entries, Entry("2026-12-03T00:00:00Z", "o/r", 2, "api", "api", 0.06)], billing="api",
                       per_run_usd=0.50, now=NOW)
    assert not full.allowed and "monthly cap of $1.00" in full.why and "2027-01-01" in full.why
    # Last month's spend does not count.
    old = guard.check([Entry("2026-11-30T23:00:00Z", "o/r", 1, "api", "api", 5.0)], billing="api",
                      per_run_usd=0.5, now=NOW)
    assert old.allowed and old.per_run_usd == 0.5


def test_the_guard_caps_plan_runs_a_day():
    guard = Guard(max_usd_month=None, max_plan_runs_day=2)
    two = [Entry("2026-12-15T01:00:00Z", "o/r", i, "claude-cli", "plan", None) for i in (1, 2)]
    decision = guard.check(two, billing="plan", per_run_usd=0.5, now=NOW)
    assert not decision.allowed and "2 plan runs today" in decision.why and "ordinary, individual usage" in decision.why
    assert guard.check(two[:1], billing="plan", per_run_usd=0.5, now=NOW).allowed
    assert Guard(None, 0).check(two * 50, billing="plan", per_run_usd=0.5, now=NOW).allowed  # 0: no cap


def test_the_action_spends_only_what_is_left_of_the_month(tmp_path):
    fake = FakeGitHub(issue=ISSUE, clone_url=make_remote(tmp_path).as_uri())
    fake.repo_comments = [bot_comment(0.90, at=datetime.now(UTC).strftime("%Y-%m-01T00:00:00Z"))]
    solve = FakeSolve()
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api, solve=solve, inputs=Inputs(max_usd=0.50, max_usd_month=1.0))
    assert result.status == "pull_request"
    budget: Budget = solve.kwargs["budget"]
    assert round(budget.max_usd, 2) == 0.10
    start = fake.made("POST", "/issues/7/comments")[0]["body"]
    assert "$0.90 of $1.00 spent this month" in start and "this run's cap is $0.10" in start
    # The end comment records this run, for the next one to count.
    end = fake.made("POST", "/issues/7/comments")[-1]["body"]
    [entry] = parse_markers(end)
    assert entry.billing == "api" and entry.usd == 0.0123 and entry.issue == 7


def test_the_action_does_not_start_once_the_month_is_spent(tmp_path):
    fake = FakeGitHub(issue=ISSUE, clone_url=make_remote(tmp_path).as_uri())
    fake.repo_comments = [bot_comment(1.00, at=datetime.now(UTC).strftime("%Y-%m-01T00:00:00Z"))]
    solve = FakeSolve()
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api, solve=solve, inputs=Inputs(max_usd_month=1.0))
    assert result.status == "capped" and result.exit_code == 0 and solve.kwargs is None
    assert api.requests == []  # not even the free key check
    [body] = [b["body"] for b in fake.made("POST", "/issues/7/comments")]
    assert "monthly cap of $1.00" in body and "max-usd-per-month" in body


def test_a_monthly_cap_that_cannot_be_checked_stops_the_run(tmp_path):
    fake = FakeGitHub(issue=ISSUE, clone_url=make_remote(tmp_path).as_uri())
    fake.repo_comments = None  # the listing fails
    solve = FakeSolve()
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api, solve=solve, inputs=Inputs(max_usd_month=1.0))
    assert result.status == "not_started" and "could not read this month's spend" in result.reason


def test_without_a_monthly_cap_nothing_is_read(tmp_path):
    fake = FakeGitHub(issue=ISSUE, clone_url=make_remote(tmp_path).as_uri())
    fake.repo_comments = None
    with FakeAnthropic(key=KEY) as api:
        result, _ = act(tmp_path, fake, api=api, solve=FakeSolve())
    assert result.status == "pull_request"
    assert not [c for c in fake.calls if c[1].endswith("/issues/comments") and c[0] == "GET"]


def test_the_inputs_for_the_caps_are_read_and_checked():
    inputs, problems = read_inputs({"ITP_MAX_USD_PER_MONTH": "25", "ITP_MAX_RUNS_PER_DAY": "4"})
    assert problems == [] and inputs.max_usd_month == 25.0 and inputs.max_runs_day == 4
    assert read_inputs({})[0].max_usd_month is None and read_inputs({})[0].max_runs_day == 10
    _, problems = read_inputs({"ITP_MAX_USD_PER_MONTH": "lots", "ITP_MAX_RUNS_PER_DAY": "-1"})
    assert "`max-usd-per-month`" in " ".join(problems) and "`max-runs-per-day`" in " ".join(problems)


def test_the_file_ledger_keeps_entries_across_restarts_and_drops_old_ones(tmp_path):
    path = tmp_path / "ledger.json"
    ledger = FileLedger(path)
    ledger.record(Entry("2026-09-01T00:00:00Z", "o/r", 1, "api", "api", 3.0))
    ledger.record(Entry(datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "o/r", 2, "api", "api", 0.2))
    again = FileLedger(path)
    assert [e.issue for e in again.entries(datetime(2026, 1, 1, tzinfo=UTC))] == [2]
    assert json.loads(path.read_text())["entries"][0]["issue"] == 2


def test_a_plan_usage_limit_pauses_the_watcher_instead_of_burning_the_queue(tmp_path, fakes):
    """The first issue hits the plan's usage limit: the watcher says so, starts nothing else, and waits."""
    import dataclasses

    from test_action_engines import local_solve
    from test_watch import REPOSITORY

    from issue_to_pr.engines import CliEngine
    from issue_to_pr.github.action import ActionRun, Context, LocalEngine
    from issue_to_pr.github.watch import WatchOptions, Watcher

    fakes.scenario(mode="usage_limit")
    fake = FakeRepo(clone_url=make_remote(tmp_path).as_uri())
    fake.add_issue(7, "First bug")
    fake.add_issue(8, "Second bug", at="2026-12-01T10:05:00Z")
    out = io.StringIO()
    ledger = FileLedger(tmp_path / "ledger.json")
    shell = {**environ(), "CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN}

    def make_run(event, should_stop):
        ctx = Context(repository=REPOSITORY, event_name="issues", event=event, api_url="https://fake.invalid",
                      server_url="https://github.example.test", run_url="", workdir=tmp_path / "work")
        return ActionRun(ctx, Inputs(engine="claude-cli"), Secrets("", TOKEN), transport=fake.transport(),
                         docker_probe=lambda: (True, "test"), solve=local_solve(tmp_path), stream=out,
                         make_engine=lambda c: CliEngine(dataclasses.replace(c, binary=fakes.claude), environ=shell),
                         should_stop=should_stop, origin="a test machine", commands=False,
                         local_engine=LocalEngine(billing="plan"), ledger=ledger)

    w = Watcher(WatchOptions(REPOSITORY, "issue-to-pr", once=True, state_file=tmp_path / "state.json"), token=TOKEN,
                make_run=make_run, environ={}, out=out, transport=fake.transport())
    w.serve()
    text = out.getvalue()
    assert "usage limit is reached" in fake.comments_on(7)[-1]
    assert fake.comments_on(8) == []  # not started
    [pause] = [line for line in text.splitlines() if line.startswith("Pausing until")]
    assert "usage limit is reached" in pause and "usage_limit" not in pause
    assert "the GitHub Action" not in text
    assert w.paused_until is not None
    [entry] = ledger.entries(datetime(2026, 1, 1, tzinfo=UTC))
    assert entry.billing == "plan" and entry.issue == 7


def test_watch_counts_plan_runs_a_day_across_restarts(tmp_path):
    from test_watch import watcher

    fake = FakeRepo(clone_url=make_remote(tmp_path).as_uri())
    for n in (7, 8, 9):
        fake.add_issue(n, f"Bug {n}", at=f"2026-12-01T10:0{n - 6}:00Z")
    ledger = FileLedger(tmp_path / "ledger.json")
    w, solves, out = watcher(tmp_path, fake, inputs=Inputs(max_usd_month=0.02), ledger=ledger,
                             solve_factory=lambda: FakeSolve(make=lambda run_id: verified_outcome(run_id, cost=0.012)))
    w.serve()
    # $0.012 each with a $0.02 month: the first runs with $0.02 left, the second with $0.008, the third is capped.
    ran = [s for s in solves if s.kwargs]
    assert len(ran) == 2 and round(ran[1].kwargs["budget"].max_usd, 3) == 0.008
    assert "monthly cap of $0.02" in fake.comments_on(9)[0]
