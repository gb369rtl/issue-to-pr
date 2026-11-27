"""Changes to existing tests: never refused outright, never passed silently.

A fix sometimes has to change an existing test, because the issue shows that
the old expected value was wrong. But rewriting an expected value is also the
easiest way to make a wrong fix pass, and the diff rules cannot tell the two
apart: one assertion line out, one in. So the verdict does two things for
every existing test file a patch changes, and hands what it finds to a person:

- it compares the file's definitions before and after (test functions, test
  methods, fixtures and helpers, module-level constants), so any edit inside
  one is named, with the changed lines;
- it runs the file's original version against the patched code. A test that
  passed before the change and fails in its original form now is one whose
  expectation the patch had to change to get a green suite.

Imports are left out of the comparison: a new test often needs one more name
from the module under test.
"""

from __future__ import annotations

import ast
import difflib
from dataclasses import dataclass, field
from typing import Any

from .rules import is_test_file, parse_patch

MAX_LINES_PER_EDIT = 40
MAX_ITEMS = 20


@dataclass(frozen=True)
class Definition:
    name: str  # "test_x", "TestX::test_y", "CASES"
    kind: str  # "test" | "helper"
    dump: str
    start: int
    end: int


@dataclass
class TestChange:
    """One existing test (or helper) that a person must look at."""

    __test__ = False  # not a pytest test class

    path: str
    name: str
    kind: str  # "test" | "helper" | "file"
    edited: bool = False
    lines: list[str] = field(default_factory=list)
    original_fails: bool = False
    failing_cases: list[str] = field(default_factory=list)
    failure: str = ""

    @property
    def test(self) -> str:
        return f"{self.path}::{self.name}" if self.name else self.path

    def to_json(self) -> dict[str, Any]:
        return {
            "test": self.test, "path": self.path, "name": self.name, "kind": self.kind, "edited": self.edited,
            "lines": self.lines, "original_fails": self.original_fails, "failing_cases": self.failing_cases,
            "failure": self.failure,
        }


def existing_test_files(patch: str) -> list[str]:
    """The test files a patch changes that existed before it (new and deleted files are not "changed")."""
    return [f.path for f in parse_patch(patch) if is_test_file(f.path) and not f.is_new and not f.is_deleted]


def _is_test_name(name: str) -> bool:
    return name.startswith("test")


def _span(node: ast.AST) -> tuple[int, int]:
    decorators = getattr(node, "decorator_list", [])
    start = min([d.lineno for d in decorators] + [node.lineno])
    return start, node.end_lineno or node.lineno


def definitions(source: str) -> dict[str, Definition] | None:
    """The file's top-level and class-level definitions, keyed by qualified name; None if it does not parse."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    out: dict[str, Definition] = {}

    def add(name: str, kind: str, node: ast.AST) -> None:
        key, n = name, 2
        while key in out:  # a name bound twice keeps both bindings apart
            key, n = f"{name} ({n})", n + 1
        start, end = _span(node)
        out[key] = Definition(key, kind, ast.dump(node, include_attributes=False), start, end)

    def targets(node: ast.AST) -> list[str]:
        if isinstance(node, ast.Assign):
            names = [t for t in node.targets]
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            names = [node.target]
        else:
            return []
        flat: list[str] = []
        for t in names:
            if isinstance(t, ast.Name):
                flat.append(t.id)
            elif isinstance(t, (ast.Tuple, ast.List)):
                flat += [e.id for e in t.elts if isinstance(e, ast.Name)]
        return flat

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # pytest's default: a function or method whose name starts with "test" is a test.
                add(prefix + node.name, "test" if _is_test_name(node.name) else "helper", node)
            elif isinstance(node, ast.ClassDef):
                walk(node.body, f"{prefix}{node.name}::")
            else:
                for name in targets(node):
                    add(prefix + name, "helper", node)

    walk(tree.body, "")
    return out


def _changed_lines(old: str, new: str, a: Definition | None, b: Definition | None) -> list[str]:
    old_lines = old.splitlines()[a.start - 1 : a.end] if a else []
    new_lines = new.splitlines()[b.start - 1 : b.end] if b else []
    lines = [
        line for line in difflib.unified_diff(old_lines, new_lines, lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("---", "+++"))
    ]
    if len(lines) > MAX_LINES_PER_EDIT:
        lines = lines[:MAX_LINES_PER_EDIT] + [f"… {len(lines) - MAX_LINES_PER_EDIT} more changed lines"]
    return lines


def edited_definitions(path: str, old: str, new: str) -> list[TestChange]:
    """Every definition of the old file that the new file changes or drops, with its changed lines."""
    before, after = definitions(old), definitions(new)
    if before is None or after is None:
        # A file that no longer parses fails collection and so the verdict; one that never parsed has no tests to compare.
        return []
    changes = []
    for name, a in before.items():
        b = after.get(name)
        if b is not None and b.dump == a.dump:
            continue
        changes.append(TestChange(path, name, a.kind, edited=True, lines=_changed_lines(old, new, a, b)))
    return changes


def case_name(path: str, nodeid: str) -> str:
    """The definition a pytest node id belongs to: "tests/t.py::test_x[1-2]" -> "test_x"."""
    rest = nodeid[len(path) + 2 :] if nodeid.startswith(path + "::") else nodeid.split("::", 1)[-1]
    return rest.split("[", 1)[0]


def merge(
    edits: list[TestChange],
    original_failures: list[dict[str, Any]],
    uncollectable: dict[str, str],
) -> list[TestChange]:
    """Combine the edits with the tests whose original version fails against the patched code.

    `original_failures` holds {"nodeid", "path", "message"} for each such test case;
    `uncollectable` maps a test file to why its original version no longer even collects.
    """
    by_key = {(e.path, e.name): e for e in edits}
    order = list(edits)
    for failure in original_failures:
        key = (failure["path"], case_name(failure["path"], failure["nodeid"]))
        item = by_key.get(key)
        if item is None:
            item = TestChange(key[0], key[1], "test")
            by_key[key] = item
            order.append(item)
        item.original_fails = True
        item.failing_cases.append(failure["nodeid"])
        if not item.failure:
            item.failure = (failure.get("message") or "")[:400]
    for path, why in uncollectable.items():
        item = TestChange(path, "", "file", original_fails=True, failure=why[:400])
        order.append(item)
    return order[:MAX_ITEMS]


def describe(items: list[dict[str, Any]]) -> str:
    """One sentence about the review items, for the verdict line and the issue comment."""
    tests = [i for i in items if i.get("kind") != "helper"]
    helpers = [i for i in items if i.get("kind") == "helper"]
    failing = [i for i in items if i.get("original_fails")]
    parts = []
    if tests:
        parts.append(f"{len(tests)} existing test{'s' if len(tests) != 1 else ''}")
    if helpers:
        parts.append(f"{len(helpers)} test helper{'s' if len(helpers) != 1 else ''}")
    what = " and ".join(parts) or "existing tests"
    text = f"The patch changes {what}"
    if failing and len(items) == 1:
        text += ", and its original version fails against the patched code, so the patch changed what it checks"
    elif len(failing) == 1:
        text += (", and 1 of them fails in its original form against the patched code, "
                 "so the patch changed what it checks")
    elif failing:
        text += (f", and {len(failing)} of them fail in their original form against the patched code, "
                 "so the patch changed what they check")
    return text + "."
