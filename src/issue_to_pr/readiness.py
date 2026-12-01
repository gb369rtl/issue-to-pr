"""Is this issue ready for an agent? A check with no model, run before anything is spent.

The criteria follow Sayagh, "What makes an issue agent-ready?" (arXiv 2512.21426, 2025-12-24): in
3,180 Copilot pull requests, well-scoped issues merged about 16% more often, self-contained ones
about 17% more, and ones with "clear expected and edge behaviors" about 11% more; issues that
depend on external configuration, environments or APIs merged less. A random forest on 32 such
criteria reached a median AUC of 72%. This check uses the ones a rule can read from the issue and
the repository:

| criterion      | weight | passes when                                                              |
|----------------|-------:|--------------------------------------------------------------------------|
| reproduction   |     25 | a code block, a traceback, a `>>>` session, a call such as `f(90)`, or steps |
| expected       |     20 | it says what was expected and what happened instead                      |
| location       |     20 | it names a file, function or class that exists in the repository         |
| tests          |     15 | the repository has tests the runner can run (a hard requirement)         |
| scope          |     10 | it is neither a few words nor a large change (refactor, rewrite, feature) |
| self_contained |     10 | it does not depend on credentials, services, networks or flaky timing    |

An issue is ready when it scores at least the minimum (60 by default), has tests, and has a
reproduction or an expected-versus-actual statement. When it is not, the issue is told exactly what
is missing, and a maintainer can run it anyway (`/agent go`, or the `<label>:go` label).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .issue import Issue, sanitize

PAPER = "https://arxiv.org/abs/2512.21426"
DEFAULT_MINIMUM = 60
TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "build", "dist", ".tox", ".nox", "site-packages",
             "__pycache__", ".mypy_cache", ".pytest_cache"}
WEIGHTS = {"reproduction": 25, "expected": 20, "location": 20, "tests": 15, "scope": 10, "self_contained": 10}

_CODE_BLOCK = re.compile(r"```|^(?: {4}|\t)\S", re.MULTILINE)
_TRACEBACK = re.compile(r"Traceback \(most recent call last\)|^\s*File \"[^\"]+\", line \d+", re.MULTILINE)
_STEPS = re.compile(r"steps to reproduce|to reproduce|repro(?:duction)?\b|minimal example|^\s*\d+\.\s+\w", re.I | re.M)
_CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_.]*)\(([^()\n]{0,80})\)")
_EXPECTED = re.compile(r"\bexpect(?:ed|s|ing)?\b|\bshould\b|\bsupposed to\b|\bwant(?:ed)?\b|\bintended\b", re.I)
_ACTUAL = re.compile(r"\breturn(?:s|ed)?\b|\bgives?\b|\bgave\b|\bgot\b|\braise[sd]?\b|\bcrash(?:es|ed)?\b|\bfails?\b|"
                     r"\bfailed\b|\berrors?\b|\bprints?\b|\boutputs?\b|\binstead\b|\bactual(?:ly)?\b|\bbut\b|\bresults? in\b",
                     re.I)
_PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:py|pyi|toml|cfg|ini|txt|json|ya?ml))\b")
_BACKTICK = re.compile(r"`([^`\n]{2,80})`")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_BIG = ("refactor", "rewrite", "redesign", "re-architect", "migrate", "migration", "overhaul", "new feature",
        "feature request", "add support for", "roadmap", "epic", "port to", "from scratch")
_EXTERNAL = ("api key", "credential", "password", "secret", "access token", "database", "production", "deploy",
             "staging server", "network", "internet", "proxy", "firewall", "flaky", "intermittent", "sometimes",
             "race condition", "gpu", "cuda", "aws", "azure", "gcp", "kubernetes", "only on windows",
             "only on macos", "on my machine", "third-party service", "webhook")
_COMMON = {"print", "len", "str", "int", "float", "list", "dict", "set", "tuple", "range", "open", "type", "isinstance",
           "main", "test", "self", "true", "false", "none", "null", "error", "value", "name", "data", "file", "self.",
           "e.g", "i.e", "etc", "see", "note"}


@dataclass(frozen=True)
class Criterion:
    key: str
    label: str
    passed: bool
    weight: int
    missing: str = ""  # what to add, when it did not pass
    found: str = ""  # what it found, when it did
    hard: bool = False  # a failure here stops the run whatever the score


@dataclass(frozen=True)
class Readiness:
    score: int
    ready: bool
    minimum: int
    criteria: list[Criterion] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"score": self.score, "ready": self.ready, "minimum": self.minimum,
                "criteria": [{"key": c.key, "passed": c.passed, "weight": c.weight, "missing": c.missing,
                              "found": c.found} for c in self.criteria]}


def _text(issue: Issue) -> str:
    return "\n\n".join([sanitize(issue.title), sanitize(issue.body), *(sanitize(c) for c in issue.comments)])


def _python_files(root: Path, limit: int = 3000) -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            out.append(Path(dirpath) / name)
            if len(out) >= limit:
                return out
    return out


def _candidates(text: str) -> tuple[list[str], list[str]]:
    """Paths and code names the issue gives."""
    paths = sorted({m.group(1) for m in _PATH.finditer(text)})
    names: set[str] = set()
    for m in _BACKTICK.finditer(text):
        inner = m.group(1).strip()
        call = _CALL.match(inner)
        name = call.group(1) if call else inner
        if _IDENT.match(name) and not _PATH.fullmatch(name):
            names.add(name)
    for m in _CALL.finditer(text):
        names.add(m.group(1))
    names = {n for n in names if len(n.rsplit(".", 1)[-1]) >= 4 and n.lower() not in _COMMON}
    return paths, sorted(names)


def _locate(root: Path | None, paths: list[str], names: list[str]) -> list[str]:
    """Which of the given paths and names exist in the repository."""
    if root is None or not root.is_dir():
        return []
    files = _python_files(root)
    rel = {p.relative_to(root).as_posix() for p in files}
    base = {p.name for p in files}
    found = [p for p in paths if p.lstrip("./") in rel or (p.rsplit("/", 1)[-1] in base and "/" not in p)]
    budget = 4_000_000
    texts: list[str] = []
    for p in files:
        if p.suffix != ".py" or budget <= 0:
            continue
        try:
            data = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        budget -= len(data)
        texts.append(data)
    corpus = "\n".join(texts)
    for name in names:
        last = name.rsplit(".", 1)[-1]
        if re.search(rf"\b(?:def|class)\s+{re.escape(last)}\b|\b{re.escape(last)}\s*=", corpus):
            found.append(name)
    return found


def assess(issue: Issue, root: Path | None, *, tests_found: bool, minimum: int = DEFAULT_MINIMUM) -> Readiness:
    text = _text(issue)
    body = sanitize(issue.body)
    low = text.lower()
    criteria: list[Criterion] = []

    calls = [m.group(0) for m in _CALL.finditer(text) if m.group(2).strip()]
    repro = []
    if _TRACEBACK.search(text):
        repro.append("a traceback")
    if _CODE_BLOCK.search(text):
        repro.append("a code block")
    if ">>>" in text:
        repro.append("an interactive session")
    if calls:
        repro.append(f"a call, `{calls[0][:60]}`")
    if _STEPS.search(text):
        repro.append("steps")
    criteria.append(Criterion(
        "reproduction", "A way to reproduce it", bool(repro), WEIGHTS["reproduction"],
        missing=("Add the smallest input that shows the bug: a code snippet, a failing example such as "
                 "`function(arguments)` with its result, or the traceback."),
        found=", ".join(repro)))

    expected, actual = _EXPECTED.search(text), _ACTUAL.search(text)
    criteria.append(Criterion(
        "expected", "Expected and actual behaviour", bool(expected and actual), WEIGHTS["expected"],
        missing="Say what you expected to happen and what happened instead.",
        found=f"\"{expected.group(0)}\" and \"{actual.group(0)}\"" if expected and actual else ""))

    paths, names = _candidates(text)
    located = _locate(root, paths, names)
    if located:
        criteria.append(Criterion("location", "Where in the code", True, WEIGHTS["location"],
                                  found=", ".join(f"`{x}`" for x in located[:6])))
    elif paths or names:
        given = ", ".join(f"`{x}`" for x in [*paths, *names][:6])
        criteria.append(Criterion("location", "Where in the code", False, WEIGHTS["location"],
                                  missing=(f"The names it gives ({given}) were not found in the repository: name the "
                                           "file, function or class as it is written in the code.")))
    else:
        criteria.append(Criterion("location", "Where in the code", False, WEIGHTS["location"],
                                  missing="Name the file, function or class involved, as it is written in the code."))

    criteria.append(Criterion(
        "tests", "Tests the runner can run", tests_found, WEIGHTS["tests"], hard=True,
        missing=("The repository has no tests the runner can find (pytest configuration or test_*.py files); "
                 "issue-to-pr only proposes a fix it can check with your own tests."),
        found="pytest tests" if tests_found else ""))

    big = [w for w in _BIG if w in low]
    length_problem = ("It is only a few words long." if len(body) < 40 and len(text) < 80 else
                      "It is very long; an agent does best on one focused problem." if len(body) > 8000 else "")
    many_files = len(paths) > 5
    scope_ok = not big and not length_problem and not many_files
    scope_missing = " ".join(x for x in (
        length_problem,
        (f"It reads as a large change ({', '.join(big[:4])}): narrow it to one small problem a test can show."
         if big else ""),
        ("It names more than five files: narrow it to one problem." if many_files else "")) if x)
    criteria.append(Criterion("scope", "A small, focused problem", scope_ok, WEIGHTS["scope"], missing=scope_missing,
                              found="one focused problem" if scope_ok else ""))

    external = [m.group(0) for w in _EXTERNAL if (m := re.search(rf"\b{re.escape(w)}\w*", low))]
    criteria.append(Criterion(
        "self_contained", "Shows with the code alone", not external, WEIGHTS["self_contained"],
        missing=(f"It depends on things the sandbox does not have ({', '.join(external[:4])}): the agent runs with no "
                 "network and no secrets, so describe a case that fails with the code alone."),
        found="" if external else "no outside service, secret or timing"))

    score = sum(c.weight for c in criteria if c.passed)
    by = {c.key: c for c in criteria}
    ready = (score >= minimum and by["tests"].passed and (by["reproduction"].passed or by["expected"].passed))
    return Readiness(score, ready, minimum, criteria)


def forced(comments: list[dict[str, Any]], labels: list[dict[str, Any]], label: str) -> str | None:
    """Whether a maintainer asked for a run anyway: a `/agent go` comment by the owner, a member or a
    collaborator, or the `<label>:go` label (adding a label takes triage access). What it was, or None."""
    go_label = f"{label}:go"
    if any((x.get("name") if isinstance(x, dict) else x) == go_label for x in labels or []):
        return f"the `{go_label}` label"
    for c in reversed(comments):
        body = (c.get("body") or "").strip()
        if body.startswith("/agent go") and (c.get("author_association") or "").upper() in TRUSTED:
            return f"`/agent go` from {(c.get('user') or {}).get('login') or 'a maintainer'}"
    return None


def not_ready_comment(result: Readiness, *, label: str | None, minimum: int) -> str:
    lines = [f"issue-to-pr did not start: this issue is not ready for an agent yet (it scored {result.score} of 100; "
             f"a run needs {minimum}, tests, and a reproduction or an expected-versus-actual statement).", "",
             "What is missing:"]
    for c in result.criteria:
        if not c.passed:
            lines.append(f"- **{c.label}.** {c.missing}")
    good = [c for c in result.criteria if c.passed]
    if good:
        lines += ["", "What it found: " + "; ".join(f"{c.label.lower()} ({c.found})" for c in good) + "."]
    lines += ["", (f"Agent pull requests on well-scoped, self-contained issues with clear expected behaviour are merged "
                   f"more often (Sayagh, 2025, on 3,180 Copilot pull requests: {PAPER}). No model was called and "
                   "nothing was spent.")]
    if label:
        lines += ["", (f"A maintainer can run it anyway: comment `/agent go`, then add the `{label}` label again; or add "
                       f"the `{label}:go` label first."), "", f"The `{label}` label has been removed."]
    else:
        lines += ["", "To run it anyway, run it again with `--readiness-min-score 0`."]
    return "\n".join(lines)
