"""A fake GitHub repository with several issues, for the watcher: the list of labelled issues, each
issue's timeline (with its `labeled` events), comments, labels, pull requests and the token's user."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from fake_github import FakeGitHub


@dataclass
class FakeRepo(FakeGitHub):
    issues: dict[int, dict[str, Any]] = field(default_factory=dict)
    timelines: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    login: str = "maintainer"
    next_event: int = 1000

    def add_issue(self, number: int, title: str, body: str = "format_duration(90) gives '1m', expected '1m30s'.",
                  label: str | None = "issue-to-pr", by: str = "maintainer", by_type: str = "User",
                  at: str = "2026-12-01T10:00:00Z") -> None:
        self.issues[number] = {"number": number, "title": title, "body": body, "user": {"login": "reporter"},
                               "author_association": "NONE", "assignees": [], "labels": [],
                               "html_url": f"https://github.com/{self.owner}/{self.repo}/issues/{number}",
                               "updated_at": at, "state": "open"}
        self.timelines.setdefault(number, [])
        if label:
            self.label(number, label, by=by, by_type=by_type, at=at)

    def label(self, number: int, label: str, by: str = "maintainer", by_type: str = "User",
              at: str = "2026-12-01T10:00:00Z") -> int:
        self.next_event += 1
        issue = self.issues[number]
        if label not in [x["name"] for x in issue["labels"]]:
            issue["labels"].append({"name": label})
        self.timelines[number].append({"id": self.next_event, "event": "labeled", "label": {"name": label},
                                       "actor": {"login": by, "type": by_type}, "created_at": at})
        return self.next_event

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        base = f"/repos/{self.owner}/{self.repo}"
        if request.method == "GET" and path == "/user":
            self.calls.append(("GET", path, None))
            return httpx.Response(200, json={"login": self.login})
        if request.method == "GET" and path == f"{base}/issues":
            self.calls.append(("GET", path, dict(request.url.params)))
            label = request.url.params.get("labels")
            found = [i for i in self.issues.values() if i["state"] == "open"
                     and label in [x["name"] for x in i["labels"]]]
            return httpx.Response(200, json=sorted(found, key=lambda i: i["number"]))
        parts = path.removeprefix(f"{base}/issues/").split("/")
        if path.startswith(f"{base}/issues/") and parts[0].isdigit() and int(parts[0]) in self.issues:
            n = int(parts[0])
            self.issue = self.issues[n]
            self.timeline = self.timelines[n]
            if request.method == "DELETE" and len(parts) == 3 and parts[1] == "labels":
                self.calls.append(("DELETE", path, None))
                self.issues[n]["labels"] = [x for x in self.issues[n]["labels"] if x["name"] != parts[2]]
                return httpx.Response(200, json=[])
        return super().handle(request)

    def comments_on(self, number: int) -> list[str]:
        return [b["body"] for m, p, b in self.calls if m == "POST" and p.endswith(f"/issues/{number}/comments")]

    def dump(self) -> str:
        return json.dumps(self.calls)
