"""An issue, and the cleaning it gets before a model sees it."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

MAX_ISSUE_CHARS = 20_000
# How a comment left out for its time ends, in the run log: "author-1 (written after the run was asked for)".
AFTER_REQUEST = "after the run was asked for"

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Characters that render as nothing but can carry hidden instructions:
# zero-width marks, bidirectional controls and Unicode tag characters.
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿\U000e0000-\U000e007f]")


def sanitize(text: str) -> str:
    """Remove the parts of issue text a person reading it on GitHub would not see."""
    text = _HTML_COMMENT.sub("", text)
    text = _INVISIBLE.sub("", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) != "Cc")
    if len(text) > MAX_ISSUE_CHARS:
        text = text[:MAX_ISSUE_CHARS] + "\n[issue text cut at 20,000 characters]"
    return text.strip()


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    comments: tuple[str, ...] = field(default_factory=tuple)
    url: str = ""
    # Comments that were not passed on, one line each ("login (association)"), for the run log.
    left_out: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_markdown(cls, path: Path, number: int = 0) -> Issue:
        """Read an issue kept as a file: first line is the title, the rest is the body."""
        text = path.read_text(encoding="utf-8")
        title, _, body = text.partition("\n")
        return cls(number=number, title=title.strip().lstrip("# ").strip(), body=body.strip())

    def as_prompt(self) -> str:
        parts = [f"Issue #{self.number}: {sanitize(self.title)}", "", sanitize(self.body)]
        for i, comment in enumerate(self.comments, start=1):
            parts += ["", f"Comment {i}:", sanitize(comment)]
        return "\n".join(parts)


def split_left_out(left_out: tuple[str, ...] | list[str]) -> tuple[list[str], list[str]]:
    """Comments left out because of who wrote them, and those left out because of when."""
    late = [x for x in left_out if x.endswith(f"{AFTER_REQUEST})")]
    return [x for x in left_out if x not in late], late


def describe_left_out(left_out: tuple[str, ...] | list[str]) -> str:
    """The run log's phrase for the comments that did not reach the model."""
    outsiders, late = split_left_out(left_out)
    parts = []
    if outsiders:
        parts.append(f"{len(outsiders)} written by someone who is neither the issue's author nor the repository's owner, "
                     "a member or a collaborator")
    if late:
        parts.append(f"{len(late)} written or edited by the issue's author {AFTER_REQUEST}")
    n = len(left_out)
    return f"{n} comment{'s' if n != 1 else ''} left out: " + "; ".join(parts)
