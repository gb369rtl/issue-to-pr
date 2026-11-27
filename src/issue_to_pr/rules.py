"""Rules a diff must pass before anything leaves the sandbox.

These are checked by the runner on the patch it extracted, never by the model.
A diff that breaks one is not pushed; the run ends with a comment naming the rule.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field

MAX_CHANGED_LINES = 300

CI_PATTERNS = (
    ".github/*",
    ".gitlab-ci.yml",
    ".circleci/*",
    ".travis.yml",
    "azure-pipelines.yml",
    "Jenkinsfile",
    ".pre-commit-config.yaml",
)
LOCK_PATTERNS = ("*.lock", "*-lock.json", "*-lock.yaml", "Pipfile.lock", "poetry.lock", "uv.lock", "pdm.lock")
TEST_CONFIG_PATTERNS = ("conftest.py", "*/conftest.py", "pytest.ini", "tox.ini", "noxfile.py", ".coveragerc")
DEPENDENCY_PATTERNS = ("requirements*.txt", "*/requirements*.txt", "setup.py", "setup.cfg", "pyproject.toml", "Pipfile", "environment.yml")
# Sections of shared config files that only matter to the test run.
TEST_CONFIG_SECTIONS = re.compile(r"^\s*\[(tool:pytest|pytest|tool\.pytest[^\]]*|coverage:[^\]]*|tool\.coverage[^\]]*)\]")
# The repository's own checks (checks.py) and the configuration of the tools they run.
CHECK_CONFIG_PATTERNS = ("ruff.toml", ".ruff.toml", "mypy.ini", ".mypy.ini", ".flake8", "pyrightconfig.json",
                         ".pylintrc", "pylintrc", ".isort.cfg")
CHECK_CONFIG_SECTIONS = re.compile(
    r"^\s*\[(tool\.issue-to-pr[^\]]*|tool\.(ruff|mypy|pyright|pylint|black|isort)[^\]]*|mypy[^\]]*|flake8|pylint[^\]]*|isort)\]"
)
DEPENDENCY_KEYS = re.compile(r"(install_requires|dependencies|requires\s*=|extras_require|optional-dependencies)", re.I)
# Decorators, a module-level `pytestmark = pytest.mark.skip`, calls that skip at run time, and unittest's forms.
SKIP_MARKERS = re.compile(
    r"(\bpytest\.mark\.(skip|skipif|xfail)\b|\bpytest\.(skip|xfail|importorskip)\(|"
    r"@unittest\.(skip|skipIf|skipUnless|expectedFailure)\b|\bself\.skipTest\(|\bSkipTest\b)"
)
TEST_DEF = re.compile(r"^\s*(async\s+)?def\s+(test\w*)\s*\(")
ASSERTION = re.compile(r"^\s*(assert\b|self\.assert\w+\(|pytest\.raises\(|with pytest\.raises)")


@dataclass
class FileDiff:
    old_path: str | None
    new_path: str | None
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    hunk_headers: list[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""

    @property
    def is_new(self) -> bool:
        return self.old_path is None

    @property
    def is_deleted(self) -> bool:
        return self.new_path is None


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    detail: str

    def __str__(self) -> str:
        return f"{self.rule}: {self.path} ({self.detail})"


def parse_patch(patch: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            current = None
        elif line.startswith("--- "):
            old = _strip_prefix(line[4:])
            current = FileDiff(old_path=old, new_path=None)
            files.append(current)
        elif line.startswith("+++ ") and current is not None and current.new_path is None and not current.added:
            current.new_path = _strip_prefix(line[4:])
        elif current is None:
            continue
        elif line.startswith("@@"):
            current.hunk_headers.append(line)
        elif line.startswith("+"):
            current.added.append(line[1:])
        elif line.startswith("-"):
            current.removed.append(line[1:])
    return files


def _strip_prefix(raw: str) -> str | None:
    path = raw.split("\t", 1)[0].strip()
    if path == "/dev/null":
        return None
    if path[:2] in ("a/", "b/"):
        path = path[2:]
    return path


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    parts = path.split("/")
    return (
        name.startswith("test_") and name.endswith(".py")
        or name.endswith("_test.py")
        or (name.endswith(".py") and any(p in ("tests", "test", "testing") for p in parts[:-1]) and name != "conftest.py")
    )


def _matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(path.rsplit("/", 1)[-1], p) for p in patterns)


def check_patch(patch: str, max_changed_lines: int = MAX_CHANGED_LINES) -> list[Violation]:
    files = parse_patch(patch)
    found: list[Violation] = []
    total = 0
    for f in files:
        path = f.path
        total += len(f.added) + len(f.removed)
        if path.startswith(".github/") or _matches(path, CI_PATTERNS):
            found.append(Violation("ci-files", path, "CI configuration may not change"))
        if _matches(path, LOCK_PATTERNS):
            found.append(Violation("lock-files", path, "lock files may not change"))
        if _matches(path, TEST_CONFIG_PATTERNS):
            found.append(Violation("test-config", path, "test configuration may not change"))
        elif path.endswith((".cfg", ".toml", ".ini")) and _touches_section(f, TEST_CONFIG_SECTIONS):
            found.append(Violation("test-config", path, "a test configuration section changed"))
        if _matches(path, CHECK_CONFIG_PATTERNS):
            found.append(Violation("check-config", path, "the configuration of the repository's checks may not change"))
        elif path.endswith((".cfg", ".toml", ".ini")) and _touches_section(f, CHECK_CONFIG_SECTIONS):
            found.append(Violation("check-config", path, "a check configuration section changed"))
        if _matches(path, DEPENDENCY_PATTERNS) and any(DEPENDENCY_KEYS.search(l) for l in f.added + f.removed):
            found.append(Violation("new-dependency", path, "dependencies may not change"))
        elif path.rsplit("/", 1)[-1].startswith("requirements") and f.added:
            found.append(Violation("new-dependency", path, "a requirement was added"))
        if is_test_file(path) and not f.is_new:
            found.extend(_weakened(f))
    if total > max_changed_lines:
        found.append(Violation("size", "(whole diff)", f"{total} changed lines, limit {max_changed_lines}"))
    return found


def _touches_section(f: FileDiff, section: re.Pattern[str]) -> bool:
    return any(section.match(h.split("@@")[-1]) for h in f.hunk_headers) or any(
        section.match(l) for l in f.added + f.removed
    )


def _weakened(f: FileDiff) -> list[Violation]:
    """An existing test file may gain tests, but may not lose, skip or soften one."""
    path = f.path
    if f.is_deleted:
        return [Violation("tests-removed", path, "an existing test file was deleted")]
    found = []
    removed_tests = {m.group(2) for l in f.removed if (m := TEST_DEF.match(l))}
    added_tests = {m.group(2) for l in f.added if (m := TEST_DEF.match(l))}
    for name in sorted(removed_tests - added_tests):
        found.append(Violation("tests-removed", path, f"{name} was deleted"))
    if any(SKIP_MARKERS.search(l) for l in f.added):
        found.append(Violation("tests-skipped", path, "a skip or xfail marker was added"))
    removed_asserts = sum(1 for l in f.removed if ASSERTION.match(l))
    added_asserts = sum(1 for l in f.added if ASSERTION.match(l))
    if removed_asserts > added_asserts:
        found.append(Violation("tests-weakened", path, f"{removed_asserts - added_asserts} assertion(s) removed"))
    return found


def split_patch(patch: str) -> tuple[str, str]:
    """Split a git patch into (test-file changes, everything else), each still a valid patch."""
    tests, source = [], []
    for chunk in re.split(r"(?m)^(?=diff --git )", patch):
        if not chunk.strip():
            continue
        m = re.match(r"diff --git a/(\S+) b/(\S+)", chunk)
        path = m.group(2) if m else ""
        (tests if is_test_file(path) else source).append(chunk)
    return "".join(tests), "".join(source)


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def added_lines(patch: str) -> dict[str, list[int]]:
    """For each file the patch adds lines to, those lines' numbers in the new file."""
    out: dict[str, list[int]] = {}
    path: str | None = None
    old_left = new_left = 0
    line_no = 0
    for line in patch.splitlines():
        if old_left > 0 or new_left > 0:
            # Inside a hunk: count lines so that a removed "-- x" is never taken for a header.
            if line.startswith("+"):
                if path is not None:
                    out.setdefault(path, []).append(line_no)
                line_no += 1
                new_left -= 1
            elif line.startswith("-"):
                old_left -= 1
            elif line.startswith("\\"):
                continue
            else:
                line_no += 1
                old_left -= 1
                new_left -= 1
            continue
        if line.startswith("+++ "):
            path = _strip_prefix(line[4:])
        elif m := _HUNK.match(line):
            old_left = int(m.group(2) if m.group(2) is not None else 1)
            new_left = int(m.group(4) if m.group(4) is not None else 1)
            line_no = int(m.group(3))
    return out
