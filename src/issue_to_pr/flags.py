"""Review flags: added lines that run commands, evaluate code, load untrusted data or open network connections.

The README's "Not solved yet" named it: the Docker sandbox stops exfiltration during the run, but
the diff rules do not read what the code does, so injected text could steer a patch into adding a
call that runs later (in CI with secrets, or in production). gh-aw runs a model-based threat
detection job; this is the deterministic version for the calls that matter most. It flags, it does
not refuse: a fix can legitimately need one of these, and a person decides.
"""

from __future__ import annotations

import re

from .rules import added_lines, parse_patch

KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("runs commands", re.compile(
        r"\bsubprocess\b|\bos\.(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*)\s*\(|\bpty\.spawn\s*\(|"
        r"\bcommands\.getoutput\s*\(")),
    ("evaluates code", re.compile(
        r"(?<![\w.])(?:eval|exec|compile)\s*\(|\b__import__\s*\(|\bimportlib\.import_module\s*\(|\bruntime\.exec\b")),
    ("loads untrusted data", re.compile(
        r"\b(?:pickle|cPickle|marshal|dill|shelve)\.(?:loads?|open|Unpickler)\b|\byaml\.(?:unsafe_)?load\s*\((?![^)]*SafeLoader)")),
    ("opens network connections", re.compile(
        r"\bsocket\b|\burllib(?:\.request|3)?\b|\burlopen\s*\(|\brequests\.\w+|\bimport requests\b|\bhttpx\b|"
        r"\baiohttp\b|\bhttp\.client\b|\bftplib\b|\bsmtplib\b|\btelnetlib\b|\bparamiko\b|\bwebsocket")),
)


def risky_lines(patch: str) -> list[dict[str, object]]:
    """Each added Python line that matches a risky kind: its file, its line in the new file, the kind, the text."""
    numbers = added_lines(patch)
    out: list[dict[str, object]] = []
    for f in parse_patch(patch):
        if not f.path.endswith(".py"):
            continue
        for text, line in zip(f.added, numbers.get(f.path, []), strict=False):
            code = text.split("#", 1)[0] if "#" in text and not _in_string(text) else text
            stripped = code.strip()
            if not stripped:
                continue
            for kind, pattern in KINDS:
                if pattern.search(stripped):
                    out.append({"path": f.path, "line": line, "kind": kind, "text": text.strip()[:200]})
                    break
    return out


def _in_string(text: str) -> bool:
    """Whether a '#' sits inside a quoted string, roughly: then the line is kept whole."""
    before = text.split("#", 1)[0]
    return before.count('"') % 2 == 1 or before.count("'") % 2 == 1


def describe(flags: list[dict[str, object]]) -> str:
    kinds = sorted({str(f["kind"]) for f in flags})
    return f"{len(flags)} added line(s) that " + ", ".join(kinds)
