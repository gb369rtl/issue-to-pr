"""The few GitHub REST calls the runner makes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .auth import RUN_PERMISSIONS, AppCredentials

API = "https://api.github.com"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
WRITE_PERMISSIONS = {"admin", "maintain", "write"}


class GitHubError(RuntimeError):
    def __init__(self, text: str, status: int = 0, message: str = ""):
        super().__init__(text)
        self.status = status
        self.message = message  # GitHub's own "message" field, when it sent one


def _scrub(value: Any, redact: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _scrub(v, redact) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, redact) for v in value]
    return value


@dataclass
class GitHub:
    """A client for one repository, authenticated with an installation token."""

    owner: str
    repo: str
    token: str
    client: httpx.Client
    # Applied to every string this client sends (the GitHub Action passes one that removes secrets).
    redact: Callable[[str], str] | None = field(default=None, repr=False)

    @property
    def base(self) -> str:
        return f"/repos/{self.owner}/{self.repo}"

    def _call(self, method: str, path: str, **kw: Any) -> Any:
        if self.redact is not None and "json" in kw:
            kw["json"] = _scrub(kw["json"], self.redact)
        resp = self.client.request(method, path, headers={**HEADERS, "Authorization": f"Bearer {self.token}"}, **kw)
        if resp.status_code >= 400:
            try:
                data = resp.json() or {}
                # A 422 often says why in errors[].message ("Draft pull requests are not supported ...").
                details = [str(e.get("message") or "") for e in data.get("errors") or [] if isinstance(e, dict)]
                message = " ".join(m for m in [str(data.get("message") or ""), *details] if m)
            except (ValueError, AttributeError):
                message = ""
            raise GitHubError(f"{method} {path} -> {resp.status_code}: {resp.text[:500]}", resp.status_code, message)
        return resp.json() if resp.content else None

    def repository(self) -> dict[str, Any]:
        return self._call("GET", self.base)

    def issue(self, number: int) -> dict[str, Any]:
        return self._call("GET", f"{self.base}/issues/{number}")

    def comments(self, number: int) -> list[dict[str, Any]]:
        return self._call("GET", f"{self.base}/issues/{number}/comments", params={"per_page": 100})

    def timeline(self, number: int, max_pages: int = 10) -> list[dict[str, Any]]:
        """The issue's timeline events (cross-references, assignments, comments), up to 1,000 of them."""
        events: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = self._call("GET", f"{self.base}/issues/{number}/timeline", params={"per_page": 100, "page": page})
            events += batch or []
            if not batch or len(batch) < 100:
                break
        return events

    def permission(self, user: str) -> str:
        return self._call("GET", f"{self.base}/collaborators/{user}/permission")["permission"]

    def can_write(self, user: str) -> bool:
        try:
            return self.permission(user) in WRITE_PERMISSIONS
        except GitHubError:
            return False

    def comment(self, number: int, body: str) -> dict[str, Any]:
        return self._call("POST", f"{self.base}/issues/{number}/comments", json={"body": body})

    def remove_label(self, number: int, label: str) -> None:
        try:
            self._call("DELETE", f"{self.base}/issues/{number}/labels/{label}")
        except GitHubError:
            pass  # already removed

    def open_pull_request(self, *, head: str, base: str, title: str, body: str, draft: bool = True) -> dict[str, Any]:
        """Open the pull request, as a draft by default: CI that uses secrets should wait for a person to look first.

        A private repository on a plan without draft pull requests answers 422; the pull request is then
        opened as a normal one, and the result says so (`"draft_refused": True`).
        """
        payload = {"head": head, "base": base, "title": title, "body": body, "draft": draft, "maintainer_can_modify": True}
        try:
            return self._call("POST", f"{self.base}/pulls", json=payload)
        except GitHubError as exc:
            if not (draft and exc.status == 422 and "draft" in exc.message.lower()):
                raise
        return {**self._call("POST", f"{self.base}/pulls", json={**payload, "draft": False}), "draft_refused": True}


def installation_token(creds: AppCredentials, installation_id: int, repo: str, client: httpx.Client) -> str:
    """A token for one repository only, with the run's minimum permissions. It expires within an hour."""
    resp = client.post(
        f"/app/installations/{installation_id}/access_tokens",
        headers={**HEADERS, "Authorization": f"Bearer {creds.app_jwt()}"},
        json={"repositories": [repo], "permissions": RUN_PERMISSIONS},
    )
    if resp.status_code >= 400:
        raise GitHubError(f"installation token -> {resp.status_code}: {resp.text[:500]}")
    return resp.json()["token"]


def new_client(transport: httpx.BaseTransport | None = None, base_url: str = API) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=30.0, transport=transport)
