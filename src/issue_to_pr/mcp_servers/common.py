"""Helpers shared by the three MCP servers."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

HIDDEN_DIRS = {".git"}
HEAD_CHARS = 2_000
TAIL_CHARS = 8_000


class PathOutsideRepo(ValueError):
    pass


def resolve_inside(root: Path, rel: str) -> Path:
    """Resolve a path the model gave, refusing anything outside the repository or in .git."""
    rel = (rel or ".").replace("\\", "/")
    if rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        raise PathOutsideRepo(f"use a path relative to the repository root, not {rel!r}")
    target = (root / rel).resolve()
    root_resolved = root.resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise PathOutsideRepo(f"{rel!r} is outside the repository")
    parts = PurePosixPath(target.relative_to(root_resolved).as_posix()).parts
    if any(p in HIDDEN_DIRS for p in parts):
        raise PathOutsideRepo(f"{rel!r} is inside .git, which the agent cannot read or change")
    return target


def trim(text: str, head: int = HEAD_CHARS, tail: int = TAIL_CHARS) -> str:
    """Keep the start and the end of long output, which is where the useful lines are."""
    if len(text) <= head + tail:
        return text
    cut = len(text) - head - tail
    return f"{text[:head]}\n... [{cut} characters cut] ...\n{text[-tail:]}"


@dataclass(frozen=True)
class Completed:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int


def run_process(
    args: list[str] | str,
    *,
    cwd: Path,
    timeout_s: float,
    shell: bool = False,
    env: dict[str, str] | None = None,
) -> Completed:
    """Run a process with a hard time limit, killing its whole process group on timeout."""
    started = time.perf_counter()
    kwargs: dict = {}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        shell=shell,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **kwargs,
    )
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        out, err = proc.communicate()
    return Completed(
        exit_code=proc.returncode if not timed_out else -1,
        stdout=out.decode("utf-8", errors="replace"),
        stderr=err.decode("utf-8", errors="replace"),
        timed_out=timed_out,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
