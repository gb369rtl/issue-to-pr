"""Which parts of an issue's thread reach the model.

The issue's title and body reach it: a maintainer read them before asking for
a run. Its comments are another matter. Anyone who can see the issue can
comment on it, so a comment is the easiest way to put instructions in front of
an agent ("Comment and Control", April 2026; "Clinejection", February 2026).
Only comments by the issue's author, or by someone GitHub marks as the
repository's owner, an organisation member or a collaborator, are passed on.
The rest are left out, and the run log says how many and whose.

The issue's author can be anyone, so their words count only as far as a
maintainer could have read them: the title and body are taken as they were
when the run was asked for (the webhook carries them), and the author's
comments written or edited after that moment are left out too.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..issue import AFTER_REQUEST

# GitHub's author_association values for people with access to the repository.
TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


@dataclass(frozen=True)
class LeftOut:
    author: str
    association: str
    url: str
    late: str = ""  # "written" or "edited" when it was left out for its time

    def __str__(self) -> str:
        if self.late:
            return f"{self.author or 'unknown'} ({self.late} {AFTER_REQUEST})"
        return f"{self.author or 'unknown'} ({self.association.lower()})"


def trusted_comments(
    issue: dict[str, Any], comments: list[dict[str, Any]], requested_at: str = ""
) -> tuple[tuple[str, ...], tuple[LeftOut, ...]]:
    """The comment bodies that may reach the model, in order, and the comments left out.

    `requested_at` is GitHub's timestamp of the label or command that asked for the run
    (ISO 8601, which compares as text); without it no comment is left out for its time.
    """
    author = ((issue.get("user") or {}).get("login") or "").lower()
    kept: list[str] = []
    left: list[LeftOut] = []
    for comment in comments:
        login = (comment.get("user") or {}).get("login") or ""
        association = (comment.get("author_association") or "NONE").upper()
        url = comment.get("html_url") or ""
        if association in TRUSTED:
            kept.append(comment.get("body") or "")
        elif author and login.lower() == author:
            if requested_at and (comment.get("created_at") or "") > requested_at:
                left.append(LeftOut(login, association, url, "written"))
            elif requested_at and (comment.get("updated_at") or "") > requested_at:
                left.append(LeftOut(login, association, url, "edited"))
            else:
                kept.append(comment.get("body") or "")
        else:
            left.append(LeftOut(login, association, url))
    return tuple(kept), tuple(left)
