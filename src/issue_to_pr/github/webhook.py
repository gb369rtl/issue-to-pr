"""The GitHub App's webhook: check the signature, decide if a run is wanted, answer at once.

    uvicorn issue_to_pr.github.webhook:app --port 8000

A run starts when the `agent:fix` label is added to an issue, or when someone
with write access comments `/agent fix`. The work happens in the background.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import FastAPI, Request, Response

from .api import installation_token, new_client
from .auth import AppCredentials, verify_signature
from .worker import Job, WorkerConfig, run_job

log = logging.getLogger("issue_to_pr.webhook")
COMMAND = "/agent fix"


def route(event: str | None, payload: dict[str, Any], label: str) -> tuple[Job | None, str]:
    """Turn a webhook delivery into a job, or say why it is ignored."""
    sender = payload.get("sender") or {}
    if sender.get("type") == "Bot":
        return None, "sent by a bot"
    issue = payload.get("issue") or {}
    if "pull_request" in issue:
        return None, "pull requests are not issues"
    repo = payload.get("repository") or {}
    installation = (payload.get("installation") or {}).get("id")
    if not (issue and repo and installation):
        return None, "not an issue event from an installation"

    def job(trigger: str, requested_at: str) -> Job:
        # The title and body as the person asking for the run saw them, and when they asked.
        return Job(
            owner=repo["owner"]["login"],
            repo=repo["name"],
            number=int(issue["number"]),
            installation_id=int(installation),
            trigger=trigger,
            requested_by=sender.get("login", ""),
            requested_at=requested_at or "",
            title=issue.get("title") or "",
            body=issue.get("body") or "",
        )

    action = payload.get("action")
    if event == "issues" and action == "labeled":
        if (payload.get("label") or {}).get("name") == label:
            return job("label", issue.get("updated_at")), "labelled"
        return None, "a different label"
    if event == "issue_comment" and action == "created":
        body = ((payload.get("comment") or {}).get("body") or "").strip()
        if body.split("\n", 1)[0].strip().lower() == COMMAND:
            # Write access is checked by the worker, with the API, before anything runs.
            return job("comment", (payload.get("comment") or {}).get("created_at")), "command comment"
        return None, "an ordinary comment"
    return None, f"event {event}/{action} is not a trigger"


class Dispatcher:
    """Runs jobs one at a time in the background and drops a duplicate for an issue already in progress."""

    def __init__(self, handle: Callable[[Job], Any], workers: int = 1):
        self._handle = handle
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="itp-job")
        self._active: set[str] = set()
        self._lock = threading.Lock()

    def submit(self, job: Job) -> bool:
        with self._lock:
            if job.key in self._active:
                return False
            self._active.add(job.key)
        self._pool.submit(self._run, job)
        return True

    def _run(self, job: Job) -> None:
        try:
            self._handle(job)
        except Exception:
            log.exception("job %s failed", job.key)
        finally:
            with self._lock:
                self._active.discard(job.key)

    def drain(self) -> None:
        self._pool.shutdown(wait=True)


def create_app(creds: AppCredentials, dispatcher: Dispatcher, label: str = "agent:fix") -> FastAPI:
    api = FastAPI(title="issue-to-pr webhook")

    @api.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @api.post("/webhook")
    async def webhook(request: Request) -> Response:
        body = await request.body()
        if not verify_signature(creds.webhook_secret, body, request.headers.get("X-Hub-Signature-256")):
            return Response(status_code=401, content='{"error": "bad signature"}', media_type="application/json")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return Response(status_code=400, content='{"error": "not JSON"}', media_type="application/json")
        job, reason = route(request.headers.get("X-GitHub-Event"), payload, label)
        if job is None:
            return Response(status_code=202, content=json.dumps({"ignored": reason}), media_type="application/json")
        accepted = dispatcher.submit(job)
        status = {"accepted": job.key} if accepted else {"ignored": f"{job.key} already has a run in progress"}
        return Response(status_code=202, content=json.dumps(status), media_type="application/json")

    return api


def _production_app() -> FastAPI:
    creds = AppCredentials.from_env()
    cfg = WorkerConfig(model=os.environ.get("LLM_MODEL", "anthropic:claude-opus-5-5"))
    if os.environ.get("GITHUB_APP_SLUG"):
        cfg.bot_login = f"{os.environ['GITHUB_APP_SLUG']}[bot]"

    def handle(job: Job) -> None:
        with new_client() as client:
            token = installation_token(creds, job.installation_id, job.repo, client)
        log.info("job %s: %s", job.key, run_job(job, token, cfg))

    return create_app(creds, Dispatcher(handle), cfg.label)


def __getattr__(name: str) -> Any:
    # `uvicorn issue_to_pr.github.webhook:app` builds the app on first access,
    # so importing this module needs no credentials.
    if name == "app":
        return _production_app()
    raise AttributeError(name)
