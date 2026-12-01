"""A fake GitHub REST API for tests: records every call and answers like the real one.

In process it is an httpx transport (`fake.transport()`); for a program run as a subprocess,
`with fake.serve() as url:` answers the same routes over real HTTP on 127.0.0.1.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    # Answers for the next POST /pulls, in order, before the normal 201: (status, body).
    pull_errors: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    headers: list[dict[str, str]] = field(default_factory=list)
    raw_bodies: list[bytes] = field(default_factory=list)
    # GET /issues/comments (every issue's comments, for the cost ledger); None makes the listing fail.
    repo_comments: list[dict[str, Any]] | None = field(default_factory=list)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append((request.method, path, body))
        self.headers.append(dict(request.headers))
        self.raw_bodies.append(bytes(request.content or b""))
        base = f"/repos/{self.owner}/{self.repo}"
        n = self.issue.get("number")
        if request.method == "GET" and path == base:
            return httpx.Response(200, json={"default_branch": "main", "clone_url": self.clone_url,
                                             "full_name": f"{self.owner}/{self.repo}"})
        if request.method == "GET" and path == f"{base}/issues/comments":
            if self.repo_comments is None:
                return httpx.Response(500, json={"message": "fake GitHub: listing failed"})
            per_page = int(request.url.params.get("per_page", 30))
            page = int(request.url.params.get("page", 1))
            return httpx.Response(200, json=self.repo_comments[(page - 1) * per_page: page * per_page])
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
            if self.pull_errors:
                status, error = self.pull_errors.pop(0)
                return httpx.Response(status, json=error)
            return httpx.Response(201, json={"number": 99, "html_url": f"https://github.com/{self.owner}/{self.repo}/pull/99",
                                             "draft": bool((body or {}).get("draft"))})
        if request.method == "POST" and path == f"{base}/issues/{n}/comments":
            return httpx.Response(201, json={"id": 1})
        if request.method == "DELETE" and path.startswith(f"{base}/issues/{n}/labels/"):
            return httpx.Response(200, json=[])
        if request.method == "POST" and path.startswith("/app/installations/"):
            return httpx.Response(201, json={"token": "ghs_test"})
        return httpx.Response(404, json={"message": f"fake GitHub has no {request.method} {path}"})

    def made(self, method: str, suffix: str) -> list[Any]:
        return [body for m, p, body in self.calls if m == method and p.endswith(suffix)]

    @contextmanager
    def serve(self) -> Iterator[str]:
        """Answer over HTTP on a free local port; yields the base URL (for GITHUB_API_URL)."""
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                content = self.rfile.read(length) if length else b""
                request = httpx.Request(self.command, f"http://fake{self.path}", headers=dict(self.headers), content=content)
                response = fake.handle(request)
                data = response.content
                self.send_response(response.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = do_PATCH = do_PUT = _answer

            def log_message(self, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            server.server_close()
