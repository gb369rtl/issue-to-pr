"""Local mode: `issue-to-pr watch owner/repo` on your own machine, and `issue-to-pr run <issue URL>`.

    issue-to-pr watch gb369rtl/demo --engine claude-cli          # polls; Ctrl-C stops it cleanly
    issue-to-pr run https://github.com/gb369rtl/demo/issues/7 --engine codex-cli

The watcher polls the repository for open issues carrying the trigger label, oldest label first,
and runs them one at a time with the engine you chose, exactly as the GitHub Action does (the same
code: github/action.py): the issue read as it was when it was labelled, the Docker sandbox with no
network, the verdict in a fresh container, the branch `issue-to-pr/issue-N`, a draft pull request
or a comment saying why not, and the label removed. It authenticates to GitHub with GITHUB_TOKEN,
GH_TOKEN, or your `gh` sign-in (`gh auth token`), and pushes with that token.

A small state file remembers each label event it has handled, by the event's id, written before
the run starts. A restart therefore never runs the same label twice: a run that was cut off (the
machine slept, the process was killed) is reported on the issue as not finished and its label
removed, so adding the label again starts a new one. A lock file keeps a second watcher off the
same repository. Ctrl-C stops the current run at its next step (the sandbox is removed, the issue
told), and a second Ctrl-C quits at once.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

import httpx

from .api import API, GitHub, GitHubError, new_client

ISSUE_URL = re.compile(r"^https://(?P<host>[^/\s]+)/(?P<owner>[A-Za-z0-9-]{1,39})/(?P<repo>[A-Za-z0-9._-]{1,100})/issues/"
                       r"(?P<number>\d{1,9})/?(?:[#?].*)?$")
REPOSITORY = re.compile(r"^(?P<owner>[A-Za-z0-9-]{1,39})/(?P<repo>[A-Za-z0-9._-]{1,100})$")


class WatchError(RuntimeError):
    """Something the person running the watcher must fix, in a sentence."""


def github_token(environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> str:
    """GITHUB_TOKEN, GH_TOKEN, or the token of your `gh` sign-in. Held in memory only."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if environ.get(name, "").strip():
            return environ[name].strip()
    try:
        done = run(["gh", "auth", "token"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        done = None
    token = (done.stdout.strip() if done is not None and done.returncode == 0 else "")
    if not token:
        raise WatchError("no GitHub token: set GITHUB_TOKEN, or sign in with `gh auth login` so `gh auth token` "
                         "gives one. It needs to read issues, push a branch, open pull requests and comment")
    return token


def state_path(repository: str, environ: Mapping[str, str]) -> Path:
    base = environ.get("XDG_STATE_HOME") or str(Path(environ.get("HOME") or Path.home()) / ".local" / "state")
    return Path(base) / "issue-to-pr" / (repository.replace("/", "__") + ".json")


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class State:
    """Each label event the watcher has handled, keyed by its id; saved atomically after every change."""

    path: Path
    repository: str
    events: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path, repository: str) -> State:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                raise WatchError(f"the state file {path} cannot be read ({exc}); move it away to start afresh") from exc
            if data.get("repository") not in (None, repository):
                raise WatchError(f"the state file {path} belongs to {data.get('repository')}, not {repository}")
            return cls(path, repository, dict(data.get("events") or {}))
        return cls(path, repository)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".state-", dir=self.path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"repository": self.repository, "events": self.events}, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, self.path)

    def seen(self, event_id: str) -> bool:
        return event_id in self.events

    def mark(self, event_id: str, **fields: Any) -> None:
        self.events.setdefault(event_id, {}).update(fields)
        self.save()

    def unfinished(self) -> list[tuple[str, dict[str, Any]]]:
        return [(k, v) for k, v in self.events.items() if v.get("status") == "started"]


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """One watcher per repository and state file: a second one is refused, not queued."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    fh = lock.open("a+")
    try:
        try:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:  # not POSIX: no lock
            pass
        except OSError as exc:
            raise WatchError(f"another watcher is already running with the state file {path}") from exc
        yield
    finally:
        fh.close()


class Stop:
    """Ctrl-C: the first asks the current run to stop at its next step; the second quits at once."""

    def __init__(self, out: TextIO) -> None:
        self.event = threading.Event()
        self.out = out
        self._previous: Any = None

    def __call__(self) -> bool:
        return self.event.is_set()

    def request(self, *_: Any) -> None:
        if self.event.is_set():
            raise KeyboardInterrupt
        self.event.set()
        print("\nStopping: the current run ends at its next step (Ctrl-C again to quit at once).", file=self.out,
              flush=True)

    @contextlib.contextmanager
    def installed(self) -> Iterator[None]:
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        self._previous = signal.signal(signal.SIGINT, self.request)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, self._previous)


def latest_label_event(timeline: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    """The most recent time the label was added to the issue (GitHub's timeline `labeled` event)."""
    found = [e for e in timeline if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == label]
    return max(found, key=lambda e: (str(e.get("created_at") or ""), int(e.get("id") or 0)), default=None)


def labelled_issues(gh: GitHub, label: str) -> list[dict[str, Any]]:
    """Open issues (not pull requests) carrying the label, up to 100."""
    items = gh._call("GET", f"{gh.base}/issues", params={"labels": label, "state": "open", "per_page": 100,
                                                          "sort": "created", "direction": "asc"}) or []
    return [i for i in items if "pull_request" not in i]


def synthetic_event(issue: dict[str, Any], label: str, labelled: dict[str, Any] | None, repository: str,
                    sender: dict[str, Any]) -> dict[str, Any]:
    """The `issues` `labeled` event the Action would have been given: the same code then handles it.

    The issue's `updated_at` is set to the moment the label was added, which is what the run uses as
    "when the run was asked for": the issue author's comments after it are left out.
    """
    at = (labelled or {}).get("created_at") or now()
    owner, _, name = repository.partition("/")
    return {"action": "labeled", "label": {"name": label}, "issue": {**issue, "updated_at": at},
            "repository": {"name": name, "full_name": repository, "owner": {"login": owner}},
            "sender": sender}


def hostname() -> str:
    with contextlib.suppress(OSError):
        return socket.gethostname()[:60]
    return "this machine"


@dataclass
class WatchOptions:
    repository: str
    label: str
    interval: float = 60.0
    once: bool = False
    state_file: Path | None = None
    api_url: str = API
    server_url: str = "https://github.com"


class Watcher:
    """Poll, pick the oldest unhandled label, run it to the end, repeat. One run at a time."""

    def __init__(self, options: WatchOptions, *, token: str, make_run: Callable[..., Any], environ: Mapping[str, str],
                 out: TextIO, transport: httpx.BaseTransport | None = None, stop: Stop | None = None) -> None:
        self.o = options
        self.token = token
        self.make_run = make_run
        self.out = out
        self.transport = transport
        self.stop = stop or Stop(out)
        self.state = State.load(options.state_file or state_path(options.repository, environ), options.repository)
        self.paused_until: datetime | None = None  # after a plan's usage limit or a rate limit
        owner, _, name = options.repository.partition("/")
        self.client = new_client(transport, base_url=options.api_url)
        self.gh = GitHub(owner, name, token, self.client)

    def say(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def serve(self) -> int:
        with locked(self.state.path), self.stop.installed():
            self.say(f"Watching {self.o.repository} for issues labelled `{self.o.label}` (state: {self.state.path}). "
                     "Ctrl-C stops.")
            self.recover()
            while not self.stop():
                try:
                    self.poll()
                except (GitHubError, httpx.HTTPError) as exc:
                    self.say(f"Could not read {self.o.repository} from GitHub ({str(exc)[:200]}); trying again "
                             f"in {self.o.interval:g} s.")
                if self.o.once or self.stop():
                    break
                wait = self.o.interval
                if self.paused_until is not None:
                    wait = max(wait, (self.paused_until - datetime.now(UTC)).total_seconds())
                self.stop.event.wait(wait)
            self.say("Stopped." if self.stop() else "Done.")
            self.client.close()
        return 0

    def recover(self) -> None:
        """Runs a previous watcher started and never finished: tell the issue, free the label, never re-run them."""
        for event_id, entry in self.state.unfinished():
            number = int(entry["issue"])
            self.say(f"Issue #{number}: a run started at {entry.get('started_at')} did not finish (the watcher was "
                     "stopped); telling the issue, removing the label.")
            with contextlib.suppress(GitHubError, httpx.HTTPError):
                self.gh.comment(number, "issue-to-pr's watcher was stopped while it worked on this issue, so that run "
                                        f"did not finish. The `{self.o.label}` label has been removed; add it again "
                                        "to start a new run.")
                self.gh.remove_label(number, self.o.label)
            self.state.mark(event_id, status="interrupted", finished_at=now())

    def paused(self) -> bool:
        if self.paused_until is None:
            return False
        if datetime.now(UTC) >= self.paused_until:
            self.paused_until = None
            return False
        return True

    def back_off(self, kind: str, reason: str) -> None:
        """A plan's usage limit, a rate limit or an overloaded API: start nothing more until it can work again."""
        wait = {"usage_limit": 3600, "rate_limit": 300, "overloaded": 300}[kind]
        until = datetime.now(UTC) + timedelta(seconds=wait)
        m = re.search(r"resets at (\d{4}-\d\d-\d\d \d\d:\d\d) UTC", reason)
        if m:
            reset = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            if reset > datetime.now(UTC):
                until = reset + timedelta(minutes=1)
        self.paused_until = until
        self.say(f"Pausing until {until:%Y-%m-%d %H:%M} UTC: {reason}. Labelled issues wait; nothing else starts.")

    def poll(self) -> None:
        if self.paused():
            return
        pending = []
        for issue in labelled_issues(self.gh, self.o.label):
            number = int(issue["number"])
            labelled = latest_label_event(self.gh.timeline(number), self.o.label)
            event_id = str((labelled or {}).get("id") or f"issue-{number}-{issue.get('updated_at')}")
            if self.state.seen(event_id):
                continue
            pending.append((str((labelled or {}).get("created_at") or ""), number, event_id, issue, labelled))
        for _, number, event_id, issue, labelled in sorted(pending, key=lambda p: (p[0], p[1])):
            if self.stop() or self.paused():
                return
            self.handle(number, event_id, issue, labelled)

    def handle(self, number: int, event_id: str, issue: dict[str, Any], labelled: dict[str, Any] | None) -> None:
        actor = (labelled or {}).get("actor") or {}
        sender = {"login": actor.get("login") or "", "type": actor.get("type") or "User"}
        self.state.mark(event_id, issue=number, status="started", started_at=now(), by=sender["login"])
        self.say(f"\nIssue #{number}: {issue.get('title', '')}")
        event = synthetic_event(issue, self.o.label, labelled, self.o.repository, sender)
        run = self.make_run(event=event, should_stop=self.stop)
        try:
            result = run.run()
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001 - recorded; the watcher goes on with the next issue
            self.state.mark(event_id, status="error", finished_at=now(), reason=str(exc)[:300])
            self.say(f"Issue #{number}: stopped on an error: {str(exc)[:300]}")
            return
        status = "stopped" if self.stop() and result.status not in ("pull_request", "branch_pushed") else "done"
        self.state.mark(event_id, status=status, result=result.status, url=result.url, run_id=result.run_id,
                        finished_at=now(), cost_usd=result.cost_usd)
        self.say(f"Issue #{number}: {result.status.replace('_', ' ')}" + (f": {result.url}" if result.url else
                                                                        (f": {result.reason}" if result.reason else "")))
        if getattr(result, "kind", "") in ("usage_limit", "rate_limit", "overloaded"):
            self.back_off(result.kind, result.reason)


def parse_issue_url(url: str) -> tuple[str, int, str]:
    """owner/repo, the number, and the server URL, from an issue's address."""
    m = ISSUE_URL.match(url.strip())
    if not m:
        raise WatchError(f"{url!r} is not an issue's address, such as https://github.com/owner/repo/issues/7")
    return f"{m['owner']}/{m['repo']}", int(m["number"]), f"https://{m['host']}"


def check_repository(value: str) -> str:
    if not REPOSITORY.match(value):
        raise WatchError(f"{value!r} is not owner/repository")
    return value


def run_issue_url(url: str, *, inputs: Any, secrets: Any, workdir: Path, out: TextIO,
                  transport: httpx.BaseTransport | None = None, api_url: str = API,
                  make_run_kwargs: Mapping[str, Any] | None = None) -> Any:
    """`issue-to-pr run <issue URL>`: that one issue, now, as the person running it asked; no label involved.

    The issue is read as it is now (the moment the run was asked for), with only the comments of the
    repository's owner, members and collaborators and of the issue's author.
    """
    from .action import ActionRun, Context

    repository, number, server_url = parse_issue_url(url)
    owner, _, name = repository.partition("/")
    with new_client(transport, base_url=api_url) as client:
        gh = GitHub(owner, name, secrets.github_token, client)
        issue = gh.issue(number)
        user = gh._call("GET", "/user") or {}
    sender = {"login": user.get("login") or "", "type": user.get("type") or "User"}
    event = synthetic_event(issue, inputs.label, {"created_at": now()}, repository, sender)
    ctx = Context(repository=repository, event_name="issues", event=event, api_url=api_url, server_url=server_url,
                  run_url="", workdir=workdir)
    run = ActionRun(ctx, inputs, secrets, transport=transport, stream=out, commands=False, labelled=False,
                    origin=f"`issue-to-pr run` on {hostname()}", **dict(make_run_kwargs or {}))
    return run.run()
