"""An issue, and the cleaning it gets before a model sees it."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

MAX_ISSUE_CHARS = 20_000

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
