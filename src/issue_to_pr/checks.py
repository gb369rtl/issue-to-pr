"""The repository's own checks (lint, type check, formatting), named in its pyproject.toml.

    [tool.issue-to-pr.checks]
    lint = "ruff check ."
    types = "mypy src"

Each command runs in the sandbox, in the repository's root, with the network
off: once before the agent starts, and again in the verdict's fresh container
after the tests. A check that passed before the change must pass after it, or
the verdict fails with the check's output and the agent tries again. A check
that already failed before is left out of the verdict and reported as such.

The table is read from the base commit, never from the patch, and the diff
rules refuse any change to it or to the checks' own configuration, so the
agent cannot switch a check off.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from dataclasses import dataclass
from typing import Any, Protocol

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
MAX_CHECKS = 10
MAX_COMMAND = 1000
TIMEOUT_S = 600
TAIL_CHARS = 2000


class Runs(Protocol):
    def run_command(self, command: str, timeout: float = TIMEOUT_S) -> tuple[int, str, bool]: ...


@dataclass(frozen=True)
class Check:
    name: str
    command: str


def read_checks(pyproject: str | None) -> tuple[list[Check], str]:
    """The checks a repository names, and a sentence saying what is wrong with its table, if anything."""
    if not pyproject or "issue-to-pr" not in pyproject:
        return [], ""
    try:
        data = tomllib.loads(pyproject)
    except tomllib.TOMLDecodeError as exc:
        return [], f"pyproject.toml could not be read as TOML ({exc}), so no checks were run"
    table = (data.get("tool") or {}).get("issue-to-pr") or {}
    raw = table.get("checks", {})
    if not isinstance(raw, dict):
        return [], 'the [tool.issue-to-pr.checks] table must map a name to a command, like lint = "ruff check ."'
    checks: list[Check] = []
    problems: list[str] = []
    for name, command in raw.items():
        if not NAME.match(name):
            problems.append(f"{name!r} is not a usable check name")
        elif not isinstance(command, str) or not command.strip() or len(command) > MAX_COMMAND:
            problems.append(f"the command for {name} must be a string of 1 to {MAX_COMMAND} characters")
        else:
            checks.append(Check(name, command.strip()))
    if len(checks) > MAX_CHECKS:
        problems.append(f"only the first {MAX_CHECKS} checks are run")
        checks = checks[:MAX_CHECKS]
    return checks, "; ".join(problems)


def run_check(box: Runs, check: Check, timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """Run one check; the result says whether it passed, with the tail of its output."""
    try:
        code, output, timed_out = box.run_command(check.command, timeout)
    except subprocess.TimeoutExpired:
        code, output, timed_out = -1, "", True
    text = output.strip()
    if timed_out:
        text = (text + "\n" if text else "") + f"[stopped after {timeout:.0f} s]"
    return {
        "name": check.name,
        "command": check.command,
        "passed": code == 0 and not timed_out,
        "exit_code": code,
        "timed_out": timed_out,
        "tail": text[-TAIL_CHARS:],
    }


def describe_baseline(results: list[dict[str, Any]], problem: str) -> str:
    """The setup step's one line: which checks passed before the agent started."""
    parts = [f"{r['name']} {'passed' if r['passed'] else 'already fails, left out of the verdict'}" for r in results]
    text = "; ".join(parts) if parts else "no checks"
    return text + (f" ({problem})" if problem else "")
