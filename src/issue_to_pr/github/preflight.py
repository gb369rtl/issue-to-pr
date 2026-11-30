"""Before a run starts: is someone already on this issue?

Duplicate pull requests were 23% of the agent pull requests that were not
merged in Ehsani et al. (arXiv 2601.15195, 600 hand-annotated PRs). So before
the runner clones anything it asks GitHub two questions, and if either answer
is yes it does not start, says why on the issue, and records a skipped run:

- Does an open pull request in this repository already reference the issue?
  (The issue's timeline lists every cross-reference: "Fixes #7" in a pull
  request's body, title or commits, or a plain mention.) That includes a draft
  this App opened earlier.
- Is the issue assigned to anyone other than this App's bot?
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Blocker:
    kind: str  # "open-pull-request" | "assignee"
    sentence: str
    refs: tuple[str, ...] = field(default_factory=tuple)

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "sentence": self.sentence, "refs": list(self.refs)}


def _repository_of(item: dict[str, Any]) -> str:
    repo = (item.get("repository") or {}).get("full_name")
    if repo:
        return repo
    # Fall back on the html_url: https://github.com/<owner>/<repo>/pull/<n>
    parts = (item.get("html_url") or "").split("/")
    return "/".join(parts[3:5]) if len(parts) > 4 else ""


def open_pull_requests(timeline: list[dict[str, Any]], full_name: str) -> list[dict[str, Any]]:
    """Open pull requests in this repository that the timeline says reference the issue, oldest first."""
    found: dict[int, dict[str, Any]] = {}
    for event in timeline:
        if event.get("event") != "cross-referenced":
            continue
        item = (event.get("source") or {}).get("issue") or {}
        if "pull_request" not in item or item.get("state") != "open":
            continue
        if _repository_of(item).lower() != full_name.lower():
            continue
        found.setdefault(int(item["number"]), {
            "number": int(item["number"]),
            "url": item.get("html_url") or "",
            "draft": bool(item.get("draft")),
            "author": (item.get("user") or {}).get("login") or "",
        })
    return [found[n] for n in sorted(found)]


def other_assignees(issue: dict[str, Any], bot_login: str, also_ok: tuple[str, ...] = ()) -> list[str]:
    people = issue.get("assignees") or ([issue["assignee"]] if issue.get("assignee") else [])
    ok = {bot_login.lower(), *(login.lower() for login in also_ok if login)}
    return [p["login"] for p in people if p.get("login") and p["login"].lower() not in ok]


def blockers(issue: dict[str, Any], timeline: list[dict[str, Any]], full_name: str, bot_login: str,
             also_ok: tuple[str, ...] = ()) -> list[Blocker]:
    """Why a run should not start on this issue; empty when nothing stands in the way.

    `also_ok` names people whose assignment is not "someone else's work": the GitHub Action
    passes whoever added the label, since a maintainer often assigns an issue to themselves.
    """
    found: list[Blocker] = []
    prs = open_pull_requests(timeline, full_name)
    if prs:
        refs = ", ".join(f"#{p['number']}" for p in prs)
        noun = "pull request" if len(prs) == 1 else "pull requests"
        found.append(Blocker("open-pull-request", f"an open {noun} already references this issue: {refs}",
                             tuple(f"#{p['number']}" for p in prs)))
    people = other_assignees(issue, bot_login, also_ok)
    if people:
        # Names in code spans, not @mentions: the comment should not notify anyone.
        names = ", ".join(f"`{p}`" for p in people)
        found.append(Blocker("assignee", f"the issue is assigned to {names}", tuple(people)))
    return found


def skip_comment(found: list[Blocker], label: str | None) -> str:
    """What the issue is told when a run does not start. Only the runner's own words and #numbers: no titles."""
    lines = ["issue-to-pr did not start a run on this issue, because " + "; and ".join(b.sentence for b in found) + "."]
    lines += ["", "Another pull request for the same issue would duplicate that work."]
    steps = []
    if any(b.kind == "open-pull-request" for b in found):
        steps.append("close or merge the open pull request")
    if any(b.kind == "assignee" for b in found):
        steps.append("unassign the issue")
    again = f"add the `{label}` label again" if label else "start the run again"
    lines += ["", f"If a run is still wanted, {' and '.join(steps)}, then {again}."]
    if label:
        lines += ["", f"The `{label}` label has been removed."]
    return "\n".join(lines)
