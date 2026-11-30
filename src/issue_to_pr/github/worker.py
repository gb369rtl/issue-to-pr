"""One job: an issue that asked for a fix becomes a draft pull request, or a comment.

The runner holds the only credential. It clones and pushes outside the sandbox;
the sandbox only ever sees the code, and only the patch comes back out.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ..agent.runner import Budget
from ..issue import Issue
from ..llm import LLM, make_llm
from ..orchestrate import solve_issue
from ..review import describe
from ..store import RunStore
from ..llm.factory import parse_spec
from .api import GitHub, new_client
from .preflight import blockers, skip_comment
from .text import failure_comment, pr_body, pr_title
from .thread import trusted_comments

log = logging.getLogger("issue_to_pr.worker")


@dataclass(frozen=True)
class Job:
    owner: str
    repo: str
    number: int
    installation_id: int
    trigger: str  # "label" or "comment"
    requested_by: str
    # From the webhook: when the run was asked for, and the issue's title and body at that moment.
    requested_at: str = ""
    title: str = ""
    body: str = ""

    @property
    def key(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass
class WorkerConfig:
    model: str = "anthropic:claude-opus-5-5"
    label: str = "agent:fix"
    budget: Budget = field(default_factory=Budget)
    test_cmd: str = "python -m pytest"
    install_cmd: str = "pip install --no-cache-dir -e ."
    db: Path = Path("runs") / "runs.sqlite3"
    bot_name: str = "issue-to-pr"
    bot_email: str = "issue-to-pr@users.noreply.github.com"
    # The App's own user on GitHub, "<app slug>[bot]": an issue assigned to it is not someone else's work.
    bot_login: str = "issue-to-pr[bot]"
    llm_factory: Callable[[str], LLM] = make_llm
    transport: httpx.BaseTransport | None = None  # tests swap in a fake GitHub


def _git_env(token: str, server_url: str = "https://github.com") -> dict[str, str]:
    """Pass the token as an HTTP header through the environment, never in a URL, argument or config file."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = dict(os.environ)
    env.update(
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0=f"http.{server_url.rstrip('/')}/.extraheader",
        GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}",
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def _git(cwd: Path, *args: str, env: dict[str, str], input: bytes | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, env=env, input=input, capture_output=True, timeout=600)
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace')[-1000:]}")
    return done.stdout.decode("utf-8", "replace")


def push_fix(clone: Path, *, branch: str, default_branch: str, patch: str, message: list[str],
             author: tuple[str, str], env: dict[str, str]) -> None:
    """Commit the verified patch on its own branch and push that branch, and only that branch.

    The branch is the issue's own (one per issue); pushing to the default branch is refused here,
    whatever the caller asks. The commit message is the runner's text: no model output enters git history.
    """
    if branch.strip("/") in ("", default_branch) or branch in ("main", "master"):
        raise ValueError(f"refusing to push to {branch!r}: a fix goes on its own branch, never the default one")
    ident = ["-c", f"user.name={author[0]}", "-c", f"user.email={author[1]}", "-c", "commit.gpgsign=false"]
    _git(clone, "switch", "-c", branch, env=env)
    _git(clone, "apply", "--index", "--whitespace=nowarn", "-", env=env, input=patch.encode("utf-8"))
    paragraphs = [arg for text in message for arg in ("-m", text)]
    _git(clone, *ident, "commit", "-q", *paragraphs, env=env)
    _git(clone, "push", "--force", "origin", f"HEAD:refs/heads/{branch}", env=env)


def _skip(job: Job, gh: GitHub, cfg: WorkerConfig, data: dict[str, Any], found: list) -> dict[str, Any]:
    """Someone is already on this issue: say why on the issue, remove the label, and record a run that never started."""
    text = skip_comment(found, cfg.label)
    reason = "not started: " + "; and ".join(b.sentence for b in found)
    log.info("job %s %s", job.key, reason)
    gh.comment(job.number, text)
    gh.remove_label(job.number, cfg.label)
    try:
        provider, model = parse_spec(cfg.model)
    except ValueError:
        provider, model = "", cfg.model
    store = RunStore(cfg.db)
    run_id = store.start_run(repository=f"{job.owner}/{job.repo}", issue_number=job.number,
                             issue_title=data.get("title") or "", base_commit="", provider=provider, model=model)
    store.add_step(run_id, 1, 0, "setup", "preflight", summary=reason, is_error=True,
                   arguments={"trigger": job.trigger, "blockers": [b.to_json() for b in found]})
    store.finish_run(run_id, status="skipped", reason=reason, cost_usd=0.0,
                     result_json={"preflight": [b.to_json() for b in found], "comment": text})
    return {"status": "skipped", "reason": reason, "blockers": [b.to_json() for b in found], "run_id": run_id}


def issue_from_github(data: dict[str, Any], comments: list[dict[str, Any]], snapshot: Job | None = None) -> Issue:
    """The issue as the model will see it: its title and body, and only the comments it may trust.

    With a `snapshot` (the job, from the webhook) the title and body are the ones at the moment the
    run was asked for, and the author's later comments are left out.
    """
    title, body, at = data.get("title") or "", data.get("body") or "", ""
    if snapshot is not None and snapshot.requested_at:
        title, body, at = snapshot.title or title, snapshot.body, snapshot.requested_at
    kept, left = trusted_comments(data, comments, requested_at=at)
    return Issue(int(data["number"]), title, body, kept, data.get("html_url", ""), left_out=tuple(str(x) for x in left))


def run_job(job: Job, token: str, cfg: WorkerConfig) -> dict[str, Any]:
    """Handle one job end to end. Returns what happened, for logs and tests."""
    client = new_client(cfg.transport)
    gh = GitHub(job.owner, job.repo, token, client)
    try:
        if job.trigger == "comment" and not gh.can_write(job.requested_by):
            log.info("ignoring %s: %s cannot write to the repository", job.key, job.requested_by)
            return {"status": "ignored", "reason": "requester lacks write access"}

        data = gh.issue(job.number)
        found = blockers(data, gh.timeline(job.number), f"{job.owner}/{job.repo}", cfg.bot_login)
        if found:
            return _skip(job, gh, cfg, data, found)
        info = gh.repository()
        issue = issue_from_github({**data, "number": job.number}, gh.comments(job.number), snapshot=job)
        if job.requested_at and ((data.get("body") or "") != job.body or (data.get("title") or "") != job.title):
            log.info("job %s: the issue was edited after the run was asked for; the text at %s is used",
                     job.key, job.requested_at)
        if issue.left_out:
            log.info("job %s: %d comment(s) left out, not by the issue's author or someone with access: %s",
                     job.key, len(issue.left_out), ", ".join(issue.left_out))
        env = _git_env(token)

        with tempfile.TemporaryDirectory(prefix="itp-clone-") as tmp:
            clone = Path(tmp) / "repo"
            _git(Path(tmp), "clone", "--depth", "1", "--branch", info["default_branch"], info["clone_url"], str(clone), env=env)
            llm = cfg.llm_factory(cfg.model)
            outcome = asyncio.run(
                solve_issue(
                    repo=clone,
                    issue=issue,
                    llm=llm,
                    store=RunStore(cfg.db),
                    repository=f"{job.owner}/{job.repo}",
                    budget=cfg.budget,
                    test_cmd=cfg.test_cmd,
                    install_cmd=cfg.install_cmd,
                )
            )
            model = llm.spec
            if outcome.ready_for_pr:
                branch = f"agent/issue-{job.number}"
                push_fix(clone, branch=branch, default_branch=info["default_branch"], patch=outcome.patch,
                         message=[pr_title(job.number, issue.title), f"Verified by issue-to-pr run {outcome.result.run_id}."],
                         author=(cfg.bot_name, cfg.bot_email), env=env)
                pr = gh.open_pull_request(
                    head=branch,
                    base=info["default_branch"],
                    title=pr_title(job.number, issue.title),
                    body=pr_body(number=job.number, issue_title=issue.title, outcome=outcome, model=model, max_attempts=cfg.budget.max_attempts),
                )
                RunStore(cfg.db).finish_run(outcome.result.run_id, pr_url=pr.get("html_url"), status="resolved")
                note = f"Opened draft pull request {pr.get('html_url')} with a verified fix."
                if outcome.review:
                    note += f" It needs a careful review before merging. {describe(outcome.review)}"
                gh.comment(job.number, note)
                result = {"status": "pull_request", "url": pr.get("html_url"), "run_id": outcome.result.run_id,
                          "needs_review": bool(outcome.review)}
            else:
                gh.comment(job.number, failure_comment(outcome=outcome, model=model, label=cfg.label))
                result = {"status": "commented", "outcome": outcome.result.status, "run_id": outcome.result.run_id}
        gh.remove_label(job.number, cfg.label)
        return result
    finally:
        client.close()
