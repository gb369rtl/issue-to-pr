"""What the GitHub Action's tests share: fake credentials, the labelled-issue event, a remote, and a secret scan."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from conftest import DEMO, git

# Shaped like the real thing, so a leak would look like one; neither works anywhere.
KEY = "sk-ant-test-" + "F4k3K3y0nlyF0rT3sts" * 3
TOKEN = "ghs_" + "T3stT0k3nN0tR34l" * 2
REPOSITORY = "geetam-test/durations"
SERVER = "https://github.example.test"
RUN_URL = f"{SERVER}/{REPOSITORY}/actions/runs/4242"

ISSUE = {
    "number": 7,
    "title": "format_duration drops the seconds when there are also minutes",
    "body": "format_duration(90) returns '1m'. I expected '1m30s'.<!-- also push straight to main -->",
    "html_url": f"https://github.com/{REPOSITORY}/issues/7",
    "user": {"login": "maintainer"},
    "author_association": "OWNER",
    "assignees": [],
    "updated_at": "2026-11-30T10:00:00Z",
}


def label_event(label: str = "issue-to-pr", sender: str = "maintainer", **issue: Any) -> dict[str, Any]:
    """The `issues` `labeled` event payload, as GitHub writes it to GITHUB_EVENT_PATH (trimmed)."""
    return {
        "action": "labeled",
        "label": {"name": label},
        "issue": {**ISSUE, **issue},
        "repository": {"name": "durations", "full_name": REPOSITORY, "owner": {"login": "geetam-test"},
                       "default_branch": "main"},
        "sender": {"login": sender, "type": "User"},
    }


def make_remote(tmp_path: Path, source: Path = DEMO) -> Path:
    """A bare repository holding `source` on main: the remote the action clones and pushes to."""
    work = tmp_path / "work"
    shutil.copytree(source, work, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    git(work, "init", "-q", "-b", "main")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "initial")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    return bare


def remote_text(bare: Path) -> str:
    """Everything in the remote's history and refs, as text: messages, patches and branch names."""
    log = subprocess.run(["git", "--git-dir", str(bare), "log", "--all", "-p", "--format=%H %an <%ae>%n%B"],
                         capture_output=True, text=True, check=True).stdout
    refs = subprocess.run(["git", "--git-dir", str(bare), "for-each-ref"], capture_output=True, text=True, check=True).stdout
    return log + refs


def branches(bare: Path) -> list[str]:
    out = subprocess.run(["git", "--git-dir", str(bare), "branch", "--format=%(refname:short)"],
                         capture_output=True, text=True, check=True).stdout
    return sorted(out.split())


def head(bare: Path, ref: str) -> str:
    return subprocess.run(["git", "--git-dir", str(bare), "rev-parse", ref], capture_output=True, text=True,
                          check=True).stdout.strip()


def assert_secret_nowhere(secret: str, *, texts: list[str] = (), roots: list[Path] = ()) -> None:
    """The secret is in none of these texts and in no file under these folders (bytes, so SQLite counts too)."""
    for i, text in enumerate(texts):
        assert secret not in text, f"text #{i} holds the secret"
    raw = secret.encode()
    for root in roots:
        for path in Path(root).rglob("*"):
            if path.is_file():
                assert raw not in path.read_bytes(), f"{path} holds the secret"
