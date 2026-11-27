"""Which parts of an issue's thread reach the model.

The issue's title and body reach it: a maintainer read them before asking for
a run. Its comments are another matter. Anyone who can see the issue can
comment on it, so a comment is the easiest way to put instructions in front of
an agent ("Comment and Control", April 2026; "Clinejection", February 2026).
Only comments by the issue's author, or by someone GitHub marks as the
repository's owner, an organisation member or a collaborator, are passed on.
The rest are left out, and the run log says how many and whose.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# GitHub's author_association values for people with access to the repository.
TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


@dataclass(frozen=True)
class LeftOut:
    author: str
    association: str
    url: str

    def __str__(self) -> str:
        return f"{self.author or 'unknown'} ({self.association.lower()})"


def trusted_comments(issue: dict[str, Any], comments: list[dict[str, Any]]) -> tuple[tuple[str, ...], tuple[LeftOut, ...]]:
    """The comment bodies that may reach the model, in order, and the comments left out."""
    author = ((issue.get("user") or {}).get("login") or "").lower()
    kept: list[str] = []
    left: list[LeftOut] = []
    for comment in comments:
        login = (comment.get("user") or {}).get("login") or ""
        association = (comment.get("author_association") or "NONE").upper()
        if (author and login.lower() == author) or association in TRUSTED:
            kept.append(comment.get("body") or "")
        else:
            left.append(LeftOut(login, association, comment.get("html_url") or ""))
    return tuple(kept), tuple(left)
