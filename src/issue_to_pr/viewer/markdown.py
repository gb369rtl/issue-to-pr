"""Render a pull-request draft's GitHub markdown for the in-app preview.

Raw HTML is never passed through: the draft holds an issue title someone typed
and text a model wrote, so both arrive as escaped text. Model text already sits
inside fenced code blocks (see github/text.py), which render as plain text.
"""

from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markupsafe import Markup

_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
_ALERT = re.compile(r"<blockquote>\s*<p>\[!(NOTE|WARNING|TIP|IMPORTANT|CAUTION)\]\s*")
_SAFE_LINK = re.compile(r'<a href="(?!https?://|#)[^"]*"')


def render_markdown(text: str) -> Markup:
    html = _md.render(text or "")
    # GitHub's alert syntax ("> [!NOTE]") becomes a labelled block instead of a literal "[!NOTE]".
    html = _ALERT.sub(lambda m: f'<blockquote class="alert"><p><strong class="alert-label">{m.group(1).title()}</strong> ', html)
    # Only web links and in-page anchors stay clickable.
    html = _SAFE_LINK.sub('<a href="#"', html)
    return Markup(html)
