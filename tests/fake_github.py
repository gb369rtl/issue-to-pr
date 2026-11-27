"""A fake GitHub REST API for tests: records every call and answers like the real one."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class FakeGitHub:
    owner: str = "geetam-test"
    repo: str = "durations"
    clone_url: str = ""
    issue: dict[str, Any] = field(default_factory=dict)
    comments: list[dict[str, Any]] = field(default_factory=list)
    permissions: dict[str, str] = field(default_factory=dict)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str, Any]] = field(default_factory=list)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append((request.method, path, body))
        base = f"/repos/{self.owner}/{self.repo}"
        n = self.issue.get("number")
        if request.method == "GET" and path == base:
            return httpx.Response(200, json={"default_branch": "main", "clone_url": self.clone_url})
        if request.method == "GET" and path == f"{base}/issues/{n}":
            return httpx.Response(200, json=self.issue)
        if request.method == "GET" and path == f"{base}/issues/{n}/comments":
            return httpx.Response(200, json=self.comments)
        if request.method == "GET" and path == f"{base}/issues/{n}/timeline":
            per_page = int(request.url.params.get("per_page", 30))
            page = int(request.url.params.get("page", 1))
            return httpx.Response(200, json=self.timeline[(page - 1) * per_page : page * per_page])
        if request.method == "GET" and path.startswith(f"{base}/collaborators/"):
            user = path.split("/")[-2]
            return httpx.Response(200, json={"permission": self.permissions.get(user, "read")})
        if request.method == "POST" and path == f"{base}/pulls":
            return httpx.Response(201, json={"number": 99, "html_url": f"https://github.com/{self.owner}/{self.repo}/pull/99"})
        if request.method == "POST" and path == f"{base}/issues/{n}/comments":
            return httpx.Response(201, json={"id": 1})
        if request.method == "DELETE" and path.startswith(f"{base}/issues/{n}/labels/"):
            return httpx.Response(200, json=[])
        if request.method == "POST" and path.startswith("/app/installations/"):
            return httpx.Response(201, json={"token": "ghs_test"})
        return httpx.Response(404, json={"message": f"fake GitHub has no {request.method} {path}"})

    def made(self, method: str, suffix: str) -> list[Any]:
        return [body for m, p, body in self.calls if m == method and p.endswith(suffix)]
