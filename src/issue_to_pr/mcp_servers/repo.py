"""The repo MCP server: search, read, list, patch and diff one repository.

Run it over stdio inside the sandbox:

    python -m issue_to_pr.mcp_servers.repo --root /workspace
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import tempfile
from pathlib import Path

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from .common import HIDDEN_DIRS, PathOutsideRepo, resolve_inside, run_process, trim

MAX_FILE_BYTES = 1_000_000
MAX_READ_LINES = 400
NOISE = ("__pycache__/", ".pyc", ".pytest_cache/", ".mypy_cache/", ".tox/", ".eggs/", ".egg-info/")

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


class SearchHit(BaseModel):
    path: str
    line: int
    text: str


class SearchResult(BaseModel):
    hits: list[SearchHit]
    files_searched: int
    truncated: bool


class FileView(BaseModel):
    path: str
    start_line: int
    end_line: int
    total_lines: int
    content: str


class PatchResult(BaseModel):
    applied: bool
    files: list[str]
    error: str | None = None


class FileChange(BaseModel):
    path: str
    added: int
    removed: int


class DiffResult(BaseModel):
    diff: str
    files: list[FileChange]
    changed_lines: int


def _is_noise(rel: str) -> bool:
    return any(n in rel for n in NOISE)


def _iter_files(root: Path, start: Path):
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = sorted(d for d in dirnames if d not in HIDDEN_DIRS and d not in ("__pycache__", ".tox", ".venv"))
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def _git(root: Path, *args: str, timeout_s: float = 60):
    return run_process(["git", "-c", "core.quotepath=off", *args], cwd=root, timeout_s=timeout_s)


def build_server(root: Path) -> MCPServer:
    root = root.resolve()
    server = MCPServer(
        name="repo",
        instructions="Read and change the repository under test. Paths are relative to the repository root.",
    )

    @server.tool(annotations=READ_ONLY)
    def search_code(pattern: str, path: str = ".", glob: str = "", regex: bool = False, max_results: int = 50) -> SearchResult:
        """Search file contents for a string (or a regular expression when regex is true).

        Returns matching lines with their file and line number. `glob` limits the
        search to matching paths, for example "*.py" or "src/**/*.py".
        """
        start = resolve_inside(root, path)
        matcher = re.compile(pattern) if regex else None
        max_results = max(1, min(max_results, 200))
        hits: list[SearchHit] = []
        searched = 0
        truncated = False
        for file in _iter_files(root, start):
            rel = file.relative_to(root).as_posix()
            if _is_noise(rel) or (glob and not fnmatch.fnmatch(rel, glob)):
                continue
            text = _read_text(file)
            if text is None:
                continue
            searched += 1
            for number, line in enumerate(text.splitlines(), start=1):
                found = matcher.search(line) if matcher else (pattern in line)
                if found:
                    if len(hits) >= max_results:
                        truncated = True
                        break
                    hits.append(SearchHit(path=rel, line=number, text=line.strip()[:300]))
            if truncated:
                break
        return SearchResult(hits=hits, files_searched=searched, truncated=truncated)

    @server.tool(annotations=READ_ONLY)
    def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> FileView:
        """Read a file, or a range of its lines, with line numbers. At most 400 lines per call."""
        target = resolve_inside(root, path)
        if not target.is_file():
            raise FileNotFoundError(f"{path!r} is not a file")
        text = _read_text(target)
        if text is None:
            raise ValueError(f"{path!r} is binary or larger than {MAX_FILE_BYTES} bytes")
        lines = text.splitlines()
        start = max(1, start_line)
        end = min(len(lines), end_line if end_line is not None else start + MAX_READ_LINES - 1)
        end = min(end, start + MAX_READ_LINES - 1)
        width = len(str(end))
        body = "\n".join(f"{n:>{width}} | {lines[n - 1]}" for n in range(start, end + 1))
        return FileView(
            path=target.relative_to(root).as_posix(),
            start_line=start,
            end_line=end,
            total_lines=len(lines),
            content=body,
        )

    @server.tool(annotations=READ_ONLY)
    def list_dir(path: str = ".") -> list[str]:
        """List a directory. Directory names end with a slash."""
        target = resolve_inside(root, path)
        if not target.is_dir():
            raise NotADirectoryError(f"{path!r} is not a directory")
        names = []
        for entry in sorted(target.iterdir(), key=lambda p: p.name):
            if entry.name in HIDDEN_DIRS or entry.name == "__pycache__":
                continue
            names.append(entry.name + ("/" if entry.is_dir() else ""))
        return names

    @server.tool(annotations=WRITES)
    def apply_patch(patch: str) -> PatchResult:
        """Apply a unified diff to the repository.

        The patch is checked with a dry run first; if any hunk does not apply,
        nothing changes and the error says which hunk failed. Paths in the patch
        are relative to the repository root (a/ and b/ prefixes are fine).
        """
        if not patch.endswith("\n"):
            patch += "\n"
        touched = _patch_paths(patch)
        for rel in touched:
            try:
                resolve_inside(root, rel)
            except PathOutsideRepo as exc:
                return PatchResult(applied=False, files=touched, error=str(exc))
        with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False, encoding="utf-8", newline="\n") as fh:
            fh.write(patch)
            patch_file = fh.name
        try:
            check = _git(root, "apply", "--check", "--recount", "--whitespace=nowarn", patch_file)
            if check.exit_code != 0:
                return PatchResult(applied=False, files=touched, error=trim(check.stderr.strip() or check.stdout))
            done = _git(root, "apply", "--recount", "--whitespace=nowarn", patch_file)
            if done.exit_code != 0:
                return PatchResult(applied=False, files=touched, error=trim(done.stderr.strip()))
            return PatchResult(applied=True, files=touched)
        finally:
            os.unlink(patch_file)

    @server.tool(annotations=READ_ONLY)
    def diff() -> DiffResult:
        """The change so far against the starting commit, including new files."""
        return repo_diff(root)

    return server


def repo_diff(root: Path) -> DiffResult:
    """Diff of the working tree against HEAD, with new files included."""
    untracked = _git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
    new_files = [f for f in untracked if f and not _is_noise(f)]
    if new_files:
        _git(root, "add", "--intent-to-add", "--", *new_files)
    text = _git(root, "diff", "--no-color", "--no-ext-diff", "HEAD").stdout
    stats = _git(root, "diff", "--numstat", "HEAD").stdout
    files: list[FileChange] = []
    for row in stats.splitlines():
        added, removed, path = (row.split("\t", 2) + ["", "", ""])[:3]
        if not path or _is_noise(path):
            continue
        a = int(added) if added.isdigit() else 0
        r = int(removed) if removed.isdigit() else 0
        files.append(FileChange(path=path, added=a, removed=r))
    return DiffResult(diff=text, files=files, changed_lines=sum(f.added + f.removed for f in files))


_PATCH_HEADER = re.compile(r"^(?:\+\+\+|---) (?:[ab]/)?(\S+)")


def _patch_paths(patch: str) -> list[str]:
    paths: list[str] = []
    for line in patch.splitlines():
        m = _PATCH_HEADER.match(line)
        if m and m.group(1) != "/dev/null" and m.group(1) not in paths:
            paths.append(m.group(1))
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    build_server(args.root).run("stdio")


if __name__ == "__main__":
    main()
