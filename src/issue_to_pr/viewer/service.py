"""Starting runs from the viewer: what it may run on, with which model, and the queue that runs them.

The browser chooses among options the server built at start-up. It sends a
repository key, never a path; a model key, never a script path; and a sandbox
name. Everything it sends is checked here before anything runs.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent.runner import Budget
from ..costs import NO_API_COST as FREE
from ..errors import friendly_error, root_cause, technical
from ..issue import MAX_ISSUE_CHARS, Issue
from ..llm import LLM, check_endpoint, make_llm
from ..llm.factory import KEY_VARS, parse_spec
from ..orchestrate import solve_issue
from ..sandbox.docker import DockerSandbox, docker_status
from ..sandbox.local import DEFAULT_TEST_CMD, LocalSandbox
from ..store import RunStore

log = logging.getLogger("issue_to_pr.viewer")

PROJECT_ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = PROJECT_ROOT / "examples"
DEMO_REPO = EXAMPLES / "demo-repo"
DEMO_SCRIPT = EXAMPLES / "demo-script.json"
DEMO_NUMBER = 7
DEFAULT_MODEL = "anthropic:claude-opus-5-5"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
PROVIDER_NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google Gemini", "openrouter": "OpenRouter",
                  "local": "Local model", "compat": "OpenAI-compatible endpoint"}
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,119}$")
GIT_IDENT = ["-c", "user.name=issue-to-pr", "-c", "user.email=issue-to-pr@localhost", "-c", "commit.gpgsign=false"]


# ---------------------------------------------------------------- repositories


@dataclass(frozen=True)
class RepoOption:
    key: str
    name: str
    kind: str  # "demo" | "local"
    path: Path
    head: str = ""
    branch: str = ""
    dirty: bool = False

    @property
    def is_demo(self) -> bool:
        return self.kind == "demo"


def _git_out(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise ValueError(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout.strip()


def describe_repo(path: Path) -> RepoOption:
    """Check that `path` is a git repository with a commit, and say what HEAD is."""
    path = path.expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"{path}: not a directory")
    try:
        top = Path(_git_out(path, "rev-parse", "--show-toplevel")).resolve()
        head = _git_out(path, "rev-parse", "--short=12", "HEAD")
    except ValueError as exc:
        raise ValueError(f"{path}: not a git repository with at least one commit ({exc})") from None
    if top != path:
        raise ValueError(f"{path}: give the repository's top folder, {top}")
    branch = _git_out(path, "branch", "--show-current") or "detached HEAD"
    dirty = bool(_git_out(path, "status", "--porcelain", "--untracked-files=no"))
    return RepoOption(key="", name=path.name, kind="local", path=path, head=head, branch=branch, dirty=dirty)


@dataclass(frozen=True)
class Catalog:
    """The repositories the viewer may run on: the bundled demo (if present) and the --repos allowlist."""

    options: tuple[RepoOption, ...]

    @classmethod
    def build(cls, repos: list[Path], demo: Path = DEMO_REPO) -> Catalog:
        options: list[RepoOption] = []
        if (demo / "ISSUE.md").is_file() and DEMO_SCRIPT.is_file():
            options.append(RepoOption(key="demo", name="demo-repo", kind="demo", path=demo))
        used = {"demo"}
        for raw in repos:
            repo = describe_repo(Path(raw))
            if any(o.path == repo.path for o in options):
                continue
            base = re.sub(r"[^a-z0-9]+", "-", repo.name.lower()).strip("-") or "repo"
            key, n = base, 2
            while key in used:
                key, n = f"{base}-{n}", n + 1
            used.add(key)
            options.append(RepoOption(key, repo.name, "local", repo.path, repo.head, repo.branch, repo.dirty))
        return cls(tuple(options))

    def get(self, key: str) -> RepoOption | None:
        return next((o for o in self.options if o.key == key), None)

    @property
    def demo(self) -> RepoOption | None:
        return self.get("demo")

    @property
    def local(self) -> list[RepoOption]:
        return [o for o in self.options if o.kind == "local"]


def demo_issue() -> tuple[str, str]:
    """The demo's issue as a title and a body (ISSUE.md: title on the first line)."""
    issue = Issue.from_markdown(DEMO_REPO / "ISSUE.md")
    return issue.title, issue.body


# ---------------------------------------------------------------- models


@dataclass(frozen=True)
class ModelOption:
    key: str  # what the form sends
    label: str
    provider: str
    spec: str = ""  # provider:model; empty when the form asks for a model id
    stand_in: bool = False

    @property
    def needs_id(self) -> bool:
        return not self.spec

    @property
    def free(self) -> bool:
        """A model on this machine or this network that nobody bills for: runs on it show no price."""
        return self.provider == "local"

    @property
    def free_text(self) -> str:
        return FREE if self.free else ""

    @property
    def detail(self) -> str:
        """The line under the option in the New run form: where its key or address comes from."""
        if self.stand_in:
            return "No model and no cost. Only for the bundled demo."
        if self.provider == "local":
            return ("A model server you run (Ollama, LM Studio, llama.cpp, vLLM) at the address in "
                    f"LOCAL_LLM_BASE_URL, {FREE}; type the model name below.")
        if self.provider == "compat":
            return ("An OpenAI-compatible endpoint at the address in COMPAT_LLM_BASE_URL; billed by whoever runs it. "
                    "Type the model id below.")
        return "Key found in the environment; type the model id below." if self.needs_id else self.spec


def provider_ready(provider: str, env: Mapping[str, str]) -> bool:
    """Whether this server can call the provider, from `env`: a key for the hosted providers; for the two that
    take an address instead of a key (the factory's has_credentials), whether one was asked for."""
    if provider == "local":  # no key is needed, so "ready" would always be true: offer it when it was asked for
        return bool(env.get("LOCAL_LLM_BASE_URL")) or (env.get("LLM_MODEL") or "").strip().startswith("local:")
    if provider == "compat":
        return bool(env.get("COMPAT_LLM_BASE_URL"))
    return any(env.get(v) for v in KEY_VARS[provider])


def model_options(env: Mapping[str, str] | None = None) -> list[ModelOption]:
    """The models this server can run: those whose provider has a key or an address in the environment, and the stand-in."""
    env = os.environ if env is None else env
    keyed = [p for p in PROVIDER_NAMES if provider_ready(p, env)]
    options: list[ModelOption] = []
    chosen = (env.get("LLM_MODEL") or "").strip()
    if chosen and not chosen.startswith("scripted:"):
        try:
            provider, _ = parse_spec(chosen)
        except ValueError:
            provider = ""
        if provider in keyed:
            options.append(ModelOption(chosen, f"{chosen} (from LLM_MODEL)", provider, chosen))
    if "anthropic" in keyed and DEFAULT_MODEL not in {o.spec for o in options}:
        options.append(ModelOption(DEFAULT_MODEL, "Claude Opus 5.5", "anthropic", DEFAULT_MODEL))
    for provider in keyed:
        if provider != "anthropic":
            options.append(ModelOption(f"{provider}:", f"{PROVIDER_NAMES[provider]}: give a model id", provider))
    options.append(ModelOption("scripted", "Scripted stand-in", "scripted", f"scripted:{DEMO_SCRIPT}", stand_in=True))
    return options


def default_model_key(options: list[ModelOption]) -> str:
    real = [o for o in options if not o.stand_in and not o.needs_id]
    return real[0].key if real else options[-1].key


# ---------------------------------------------------------------- the form


@dataclass(frozen=True)
class Limits:
    attempts: int = 3
    max_usd: float = 5.0
    max_minutes: float = 20.0
    effort: str = "high"


@dataclass(frozen=True)
class RunRequest:
    repo: RepoOption
    issue: Issue
    model: ModelOption
    spec: str
    sandbox: str  # "docker" | "local"
    limits: Limits

    @property
    def budget(self) -> Budget:
        return Budget(max_usd=self.limits.max_usd, max_seconds=self.limits.max_minutes * 60, max_attempts=self.limits.attempts)


def _number(raw: str, low: float, high: float, default: float, label: str, errors: dict[str, str], key: str) -> float:
    raw = (raw or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        errors[key] = f"{label} must be a number."
        return default
    if not low <= value <= high:
        errors[key] = f"{label} must be between {low:g} and {high:g}."
        return default
    return value


def parse_form(
    form: Mapping[str, str],
    catalog: Catalog,
    models: list[ModelOption],
    docker: tuple[bool, str],
) -> tuple[RunRequest | None, dict[str, str]]:
    """Check a submitted New run form. Returns the request, or the errors keyed by field, each a sentence."""
    errors: dict[str, str] = {}
    repo = catalog.get(form.get("repo", ""))
    if repo is None:
        errors["repo"] = "Choose one of the listed repositories."
    title = " ".join((form.get("title") or "").split())
    body = (form.get("body") or "").replace("\r\n", "\n").strip()
    if not title:
        errors["title"] = "Give the issue a title."
    elif len(title) > 300:
        errors["title"] = "Keep the title under 300 characters."
    if not body:
        errors["body"] = "Describe the issue: what happens, and what you expected instead."
    elif len(body) > MAX_ISSUE_CHARS:
        errors["body"] = f"The issue text is limited to {MAX_ISSUE_CHARS:,} characters."
    number = 0
    raw_number = (form.get("number") or "").strip().lstrip("#")
    if raw_number:
        if raw_number.isdigit() and int(raw_number) < 10**9:
            number = int(raw_number)
        else:
            errors["number"] = "The issue number must be a whole number, or left empty."

    model = next((m for m in models if m.key == form.get("model")), None)
    spec = ""
    if model is None:
        errors["model"] = "Choose one of the listed models."
    elif model.needs_id:
        model_id = (form.get(f"model_id_{model.provider}") or "").strip()
        if not model_id:
            errors["model"] = f"Give the {PROVIDER_NAMES[model.provider]} model id to use."
        elif not MODEL_ID.match(model_id):
            errors["model"] = "That model id has characters a model id never has."
        else:
            spec = f"{model.provider}:{model_id}"
    else:
        spec = model.spec
    if model is not None and model.stand_in and repo is not None and not repo.is_demo:
        errors["model"] = (
            "The scripted stand-in only knows the demo issue's fix, so it cannot work on your repository. "
            "Set a provider key (for example ANTHROPIC_API_KEY) and restart the server, or choose the bundled demo."
        )

    sandbox = form.get("sandbox", "")
    if sandbox not in ("docker", "local"):
        errors["sandbox"] = "Choose a sandbox."
    elif sandbox == "docker" and not docker[0]:
        errors["sandbox"] = f"Docker is not available here ({docker[1]}). Choose the local sandbox, or start Docker and reload."

    attempts = _number(form.get("attempts", ""), 1, 5, 3, "Attempts", errors, "attempts")
    if attempts != int(attempts):
        errors["attempts"] = "Attempts must be a whole number."
    limits = Limits(
        attempts=int(attempts),
        max_usd=_number(form.get("max_usd", ""), 0.01, 100, 5.0, "The cost limit", errors, "max_usd"),
        max_minutes=_number(form.get("max_minutes", ""), 1, 120, 20.0, "The time limit", errors, "max_minutes"),
        effort=form.get("effort") if form.get("effort") in EFFORTS else "high",
    )
    if errors or repo is None or model is None:
        return None, errors
    return RunRequest(repo, Issue(number=number, title=title, body=body), model, spec, sandbox, limits), {}


# ---------------------------------------------------------------- the queue


@dataclass
class Settings:
    install_cmd: str = "pip install --no-cache-dir -e ."
    docker_test_cmd: str = "python -m pytest"
    local_test_cmd: str = DEFAULT_TEST_CMD
    scratch: Path | None = None  # parent for per-run scratch directories; default: the system temp dir


@dataclass
class _Job:
    run_id: str
    request: RunRequest
    stop: threading.Event = field(default_factory=threading.Event)
    started: bool = False


class RunManager:
    """Runs viewer-started runs in the background, `workers` at a time, and stops them on request."""

    ORIGIN = "viewer"

    def __init__(
        self,
        store: RunStore,
        settings: Settings | None = None,
        workers: int = 1,
        llm_factory: Callable[[str], LLM] = make_llm,
    ):
        self.store = store
        self.settings = settings or Settings()
        self._llm_factory = llm_factory
        self._pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="itp-run")
        self._jobs: dict[str, _Job] = {}
        self._futures: dict[str, concurrent.futures.Future] = {}
        self._lock = threading.Lock()
        self._closed = False

    # --- lifecycle

    def recover(self) -> int:
        """Mark runs an earlier viewer left queued or running as stopped. One viewer per runs database.

        Runs started from the command line or the webhook are left alone: they may still be going.
        """
        mine = self.store.run_ids_with_step("setup", "request")
        stale = [r for r in self.store.runs_with_status("queued", "running") if r["id"] in mine]
        for run in stale:
            self.store.finish_run(run["id"], status="stopped", reason="stopped because the server restarted while it was in progress")
        return len(stale)

    def shutdown(self, timeout: float = 30.0) -> None:
        """Stop everything: queued runs are marked stopped at once, running ones stop at their next check.

        Waits up to `timeout` seconds for running runs to reach that check and clean up their sandbox.
        """
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
            futures = [self._futures[j.run_id] for j in jobs if j.started and j.run_id in self._futures]
        for job in jobs:
            job.stop.set()
            if not job.started:
                self.store.finish_run(job.run_id, status="stopped", reason="stopped because the server shut down before it started",
                                      cost_usd=0.0)
        self._pool.shutdown(wait=False, cancel_futures=True)
        concurrent.futures.wait(futures, timeout=timeout)

    # --- the API the routes use

    def submit(self, request: RunRequest) -> str:
        with self._lock:
            if self._closed:
                raise RuntimeError("the server is shutting down")
        issue = request.issue
        provider, model = parse_spec(request.spec)
        repository = "demo-repo" if request.repo.is_demo else request.repo.name
        run_id = self.store.start_run(
            repository=repository, issue_number=issue.number, issue_title=issue.title,
            base_commit=request.repo.head, provider=provider,
            model=DEMO_SCRIPT.name if provider == "scripted" else model, status="queued",
        )
        self.store.add_step(
            run_id, 1, 0, "setup", "request",
            summary=f"started from the viewer: {request.sandbox} sandbox, {'stand-in' if request.model.stand_in else request.spec}",
            arguments={
                "origin": self.ORIGIN, "repository": request.repo.key, "sandbox": request.sandbox,
                "model": "scripted stand-in" if request.model.stand_in else request.spec,
                "attempts": request.limits.attempts, "max_usd": request.limits.max_usd,
                "max_minutes": request.limits.max_minutes, "effort": request.limits.effort,
            },
        )
        job = _Job(run_id, request)
        with self._lock:
            self._jobs[run_id] = job
            self._futures[run_id] = self._pool.submit(self._run, job)
        return run_id

    def stop(self, run_id: str) -> bool:
        """Ask a run to stop. A queued run never starts; a running one stops at its next check."""
        with self._lock:
            job = self._jobs.get(run_id)
        if job is None:
            return False
        job.stop.set()
        if not job.started:
            self.store.finish_run(run_id, status="stopped", reason="stopped on request before it started", cost_usd=0.0)
        return True

    def is_managed(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._jobs

    def stopping(self, run_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(run_id)
        return bool(job and job.stop.is_set())

    def queued_ahead(self, run_id: str) -> int:
        """How many of this server's runs were submitted before this one and have not finished."""
        with self._lock:
            ids = list(self._jobs)
        return ids.index(run_id) if run_id in ids else 0

    # --- the work

    def _prepare(self, request: RunRequest, scratch: Path) -> Path:
        """The repository the sandbox snapshots: a fresh git copy of the demo, or the allowlisted repository."""
        if not request.repo.is_demo:
            return request.repo.path
        # The same steps as the README's demo: copy it, then make it a git repository with one commit.
        root = scratch / "demo-repo"
        shutil.copytree(request.repo.path, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.egg-info"))
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], [*GIT_IDENT, "commit", "-qm", "init"]):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, timeout=60)
        return root

    def _run(self, job: _Job) -> None:
        run_id, request = job.run_id, job.request
        with self._lock:
            job.started = True
        if job.stop.is_set():
            self._forget(run_id)
            return
        scratch = Path(tempfile.mkdtemp(prefix="itp-run-", dir=self.settings.scratch))
        try:
            self.store.update_run(run_id, status="running")
            provider, model = parse_spec(request.spec)
            if provider == "local":
                # Before a sandbox is built: is a model server there, and does it have this model? One cheap request
                # to the address in the environment, never one from the form.
                check = check_endpoint("local", model=model)
                if not check.ok:
                    self.store.finish_run(run_id, status="error", reason=check.message, cost_usd=0.0,
                                          result_json={"error": check.message})
                    return
            repo = self._prepare(request, scratch)
            name = "demo" if request.repo.is_demo else request.repo.name
            if request.sandbox == "docker":
                sandbox: DockerSandbox | LocalSandbox = DockerSandbox(
                    repo=repo, name=name, test_cmd=self.settings.docker_test_cmd, install_cmd=self.settings.install_cmd,
                )
            else:
                (scratch / "local").mkdir()
                sandbox = LocalSandbox(repo=repo, name=name, test_cmd=self.settings.local_test_cmd, scratch=scratch / "local")
            llm = self._llm_factory(request.spec)
            asyncio.run(
                solve_issue(
                    repo=repo, issue=request.issue, llm=llm, store=self.store,
                    repository="demo-repo" if request.repo.is_demo else request.repo.name,
                    budget=request.budget, effort=request.limits.effort, sandbox=sandbox,
                    run_id=run_id, should_stop=job.stop.is_set, describe_error=friendly_error,
                )
            )
        except Exception as exc:  # the run page shows the sentence; the log keeps the detail
            log.warning("run %s ended on an error: %r", run_id, root_cause(exc))
            run = self.store.run(run_id)
            if run is not None and self._closed and run["status"] in ("queued", "running", "error"):
                self.store.finish_run(run_id, status="stopped", reason="stopped because the server shut down")
            elif run is not None and run["status"] in ("queued", "running"):
                # Failed before the orchestrator took over (preparing the repository, building the model).
                self.store.finish_run(run_id, status="error", reason=friendly_error(exc), result_json={"error": technical(exc)})
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
            self._forget(run_id)

    def _forget(self, run_id: str) -> None:
        with self._lock:
            self._jobs.pop(run_id, None)
            self._futures.pop(run_id, None)


# ---------------------------------------------------------------- docker status, cached


class DockerProbe:
    """`docker info` takes a moment, so its answer is kept for `ttl` seconds."""

    def __init__(self, ttl: float = 30.0, probe: Callable[[], tuple[bool, str]] = docker_status):
        self._ttl = ttl
        self._probe = probe
        self._at = 0.0
        self._value: tuple[bool, str] = (False, "not checked yet")
        self._lock = threading.Lock()

    def __call__(self) -> tuple[bool, str]:
        with self._lock:
            if time.monotonic() - self._at > self._ttl:
                self._value = self._probe()
                self._at = time.monotonic()
            return self._value


def docker_hint(docker: tuple[bool, str], env: Mapping[str, str] | None = None) -> str:
    """What to do about a missing Docker, when this server runs in the project's own container."""
    env = os.environ if env is None else env
    if docker[0] or not env.get("ISSUE_TO_PR_IN_CONTAINER"):
        return ""
    if "permission denied" in docker[1]:
        return "Set DOCKER_GID to the group that owns /var/run/docker.sock on the host, and start the container again."
    return ("This container has no Docker socket, on purpose: it is the safe default. "
            "The README's Docker section explains the docker profile, and what mounting the socket gives away.")


def configuration(models: list[ModelOption], docker: tuple[bool, str], catalog: Catalog) -> dict[str, Any]:
    """What /healthz and the pages say about this server. Never a key: only which providers have one."""
    return {
        "providers_with_keys": sorted({m.provider for m in models if not m.stand_in}),
        "default_model": default_model_key(models),
        "stand_in_only": all(m.stand_in for m in models),
        "docker": {"available": docker[0], "detail": docker[1]},
        "repositories": [o.name for o in catalog.options],
    }
