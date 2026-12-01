"""Is this issue ready for an agent? A check with no model, before anything is spent.

Criteria from Sayagh (arXiv 2512.21426, 2025): in 3,180 Copilot pull requests, well-scoped issues
merged about 16% more, self-contained ones about 17% more, and ones with clear expected and edge
behaviour about 11% more; issues that depend on external configuration, environments or APIs merged
less. The check scores what a reader of the issue can see, and says exactly what is missing.
"""

from __future__ import annotations

from conftest import DEMO

from issue_to_pr.issue import Issue
from issue_to_pr.readiness import assess, forced, not_ready_comment


def issue(body: str, title: str = "format_duration drops the seconds", comments: tuple[str, ...] = ()) -> Issue:
    return Issue(number=7, title=title, body=body, comments=comments)


GOOD = "`format_duration(90)` returns `\"1m\"`. I expected `\"1m30s\"`."


def test_the_demo_issue_is_ready():
    result = assess(Issue.from_markdown(DEMO / "ISSUE.md", number=7), DEMO, tests_found=True)
    assert result.ready and result.score == 100
    assert {c.key for c in result.criteria if c.passed} == {"reproduction", "expected", "location", "tests", "scope",
                                                           "self_contained"}


def test_a_vague_issue_is_not_ready_and_says_exactly_what_is_missing():
    result = assess(issue("The durations are broken, please fix asap!!", title="Bug"), DEMO, tests_found=True)
    assert not result.ready and result.score < 60
    missing = {c.key for c in result.criteria if not c.passed}
    assert {"reproduction", "expected", "location"} <= missing
    text = " ".join(c.missing for c in result.criteria if not c.passed)
    assert "smallest input that shows the bug" in text and "what you expected" in text


def test_a_traceback_counts_as_a_reproduction_and_names_the_code():
    body = ("Calling it on a negative number crashes:\n\n```\nTraceback (most recent call last):\n"
            "  File \"durations/__init__.py\", line 30, in format_duration\nValueError: bad\n```\n"
            "It should raise a clear error instead of this.")
    result = assess(issue(body), DEMO, tests_found=True)
    by = {c.key: c for c in result.criteria}
    assert by["reproduction"].passed and by["location"].passed and by["expected"].passed
    assert "durations/__init__.py" in by["location"].found


def test_names_that_are_not_in_the_repository_do_not_count_as_a_location():
    result = assess(issue("`frobnicate_widget()` returns 1 but I expected 2.\n\nSee `widgets/core.py`."), DEMO,
                    tests_found=True)
    location = next(c for c in result.criteria if c.key == "location")
    assert not location.passed and "not found in the repository" in location.missing


def test_no_tests_in_the_repository_is_a_hard_stop():
    result = assess(issue(GOOD), DEMO, tests_found=False)
    assert not result.ready and next(c for c in result.criteria if c.key == "tests").hard


def test_a_feature_request_with_external_dependencies_is_flagged():
    body = ("Add support for a new export format and refactor the whole module so it can deploy to production "
            "with our database credentials and the payment API key. " * 3)
    result = assess(issue(body, title="Rewrite exports"), DEMO, tests_found=True)
    by = {c.key: c for c in result.criteria}
    assert not by["scope"].passed and not by["self_contained"].passed
    assert "refactor" in by["scope"].missing and "credentials" in by["self_contained"].missing


def test_a_maintainer_can_force_a_run():
    trusted = [{"body": "/agent go", "author_association": "MEMBER", "user": {"login": "m"}}]
    stranger = [{"body": "/agent go", "author_association": "NONE", "user": {"login": "x"}}]
    assert forced(trusted, labels=[], label="issue-to-pr") == "`/agent go` from m"
    assert forced(stranger, labels=[], label="issue-to-pr") is None
    assert forced([], labels=[{"name": "issue-to-pr:go"}], label="issue-to-pr") == "the `issue-to-pr:go` label"


def test_the_comment_lists_the_gaps_cites_the_paper_and_says_how_to_force():
    result = assess(issue("It is broken."), DEMO, tests_found=True)
    text = not_ready_comment(result, label="issue-to-pr", minimum=60)
    assert text.startswith("issue-to-pr did not start: this issue is not ready for an agent yet")
    assert f"scored {result.score} of 100" in text and "needs 60" in text
    assert "https://arxiv.org/abs/2512.21426" in text and "No model was called" in text
    assert "`/agent go`" in text and "`issue-to-pr:go`" in text
    for c in result.criteria:
        if not c.passed:
            assert c.missing in text


# ---------------------------------------------------------------- in the Action: before anything is spent


def _act(tmp_path, issue_fields=None, comments=(), inputs=None):
    from action_support import ISSUE, KEY, label_event, make_remote
    from fake_anthropic import FakeAnthropic
    from fake_github import FakeGitHub
    from test_action import FakeSolve, act

    from issue_to_pr.github.action import Inputs

    fake = FakeGitHub(issue={**ISSUE, **(issue_fields or {})}, clone_url=make_remote(tmp_path).as_uri(),
                      comments=list(comments))
    solve = FakeSolve()
    with FakeAnthropic(key=KEY) as api:
        result, log = act(tmp_path, fake, api=api, solve=solve, inputs=inputs or Inputs(),
                          event=label_event(**(issue_fields or {})))
    bodies = [b["body"] for b in fake.made("POST", "/issues/7/comments")]
    return result, log, solve, fake, bodies, api


VAGUE = {"title": "Durations bug", "body": "The durations are broken, please fix asap!!"}


def test_an_issue_that_is_not_ready_is_told_what_is_missing_and_nothing_is_spent(tmp_path):
    result, log, solve, fake, bodies, api = _act(tmp_path, VAGUE)
    assert result.status == "not_ready" and result.exit_code == 0 and solve.kwargs is None
    [body] = bodies
    assert body.startswith("issue-to-pr did not start: this issue is not ready for an agent yet")
    assert "**A way to reproduce it.**" in body and "https://arxiv.org/abs/2512.21426" in body
    assert fake.made("DELETE", "/labels/issue-to-pr") and fake.made("POST", "/pulls") == []
    assert not [r for r in api.requests if r.path.startswith("/v1/messages")]  # no model call
    assert "Readiness: " in log and "not ready" in log
    assert "status=not_ready" in (tmp_path / "output").read_text()


def test_a_maintainers_agent_go_runs_it_anyway_and_the_start_comment_says_so(tmp_path):
    go = {"body": "/agent go", "author_association": "MEMBER", "user": {"login": "lead"},
          "created_at": "2026-11-30T09:00:00Z", "updated_at": "2026-11-30T09:00:00Z"}
    result, _, solve, _, bodies, _ = _act(tmp_path, VAGUE, comments=[go])
    assert result.status == "pull_request" and solve.kwargs is not None
    assert "run anyway: `/agent go` from lead" in bodies[0]


def test_an_agent_go_from_someone_outside_the_repository_does_not_count(tmp_path):
    go = {"body": "/agent go", "author_association": "NONE", "user": {"login": "drive-by"},
          "created_at": "2026-11-30T09:00:00Z", "updated_at": "2026-11-30T09:00:00Z"}
    result, _, solve, _, _, _ = _act(tmp_path, VAGUE, comments=[go])
    assert result.status == "not_ready" and solve.kwargs is None


def test_the_go_label_runs_it_anyway(tmp_path):
    result, _, solve, _, _, _ = _act(tmp_path, {**VAGUE, "labels": [{"name": "issue-to-pr"}, {"name": "issue-to-pr:go"}]})
    assert result.status == "pull_request" and solve.kwargs is not None


def test_a_minimum_of_zero_turns_the_check_off(tmp_path):
    from issue_to_pr.github.action import Inputs, read_inputs

    result, _, solve, _, bodies, _ = _act(tmp_path, VAGUE, inputs=Inputs(readiness_min_score=0))
    assert result.status == "pull_request" and "Ready for an agent" not in bodies[0]
    assert read_inputs({"ITP_READINESS_MIN_SCORE": "0"})[0].readiness_min_score == 0
    assert "`readiness-min-score`" in read_inputs({"ITP_READINESS_MIN_SCORE": "200"})[1][0]


def test_a_ready_issue_runs_and_its_score_is_in_the_start_comment(tmp_path):
    result, _, solve, _, bodies, _ = _act(tmp_path)
    assert result.status == "pull_request" and "- Ready for an agent: 100 of 100" in bodies[0]
