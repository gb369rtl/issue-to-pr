"""The GitHub Action: a labelled issue becomes a draft pull request, or a comment, in the repository's own workflow.

    - uses: gb369rtl/issue-to-pr@main
      with:
        anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}

action.yml runs `issue-to-pr action` on the runner. The run is the product's own: the issue
read as it was when it was labelled (comments only from people the repository trusts), the
Docker sandbox with no network and no token, the agent's tools over MCP, and the verdict
computed in a fresh container. What this module adds is the Action's side of it:

- the event and the inputs, checked before anything runs;
- the user's key: taken out of the process environment at once, so no subprocess (git,
  docker, the MCP servers) inherits it; checked with GET /v1/models, which costs nothing;
  sent only to Anthropic; never written, logged or posted. Every line this module writes
  or sends also goes through a redactor, as a second guard;
- the cap: Budget(stop_before_cap=True), so the run stops before a call would pass it;
- the comments: one when it starts, one when it ends (the pull request, or why it stopped
  in one plain sentence), and the label removed so that adding it again starts a new run;
- the branch issue-to-pr/issue-N, one per issue, never the default branch;
- the job summary, the step outputs, and the run's trajectory for the artifact upload.

Untrusted text (the issue, the model's words, tool output) can reach the log, so workflow
commands are switched off with ::stop-commands:: while the run prints, and switched back on
only for this module's own annotations at the end.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import secrets as pysecrets
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import httpx

from .. import __version__
from ..agent.runner import Budget
from ..attest import change_diff, with_record
from ..attest import record as attest_record
from ..engines import ENGINES, CliEngine, EngineConfig, EngineError
from ..engines.errors import not_installed
from ..errors import friendly_error, root_cause
from ..flags import describe as describe_flags
from ..orchestrate import Outcome, solve_issue
from ..ledger import CommentLedger, Entry, Guard, Ledger, marker, month_start
from ..readiness import DEFAULT_MINIMUM, Readiness, assess, forced, not_ready_comment
from ..review import describe
from ..sandbox.docker import docker_status
from ..store import RunStore, trajectory_text
from .api import API, GitHub, GitHubError, new_client
from .preflight import blockers, skip_comment
from .revise import Trigger, classify, revise
from .text import failure_comment, pr_body, pr_title, quoted
from .worker import Job, _git, _git_env, issue_from_github, push_fix
from .workflow import (
    DEFAULT_EFFORT,
    DEFAULT_LABEL,
    DEFAULT_MODEL,
    EFFORTS,
    MODELS,
    SECRET,
    label_problem,
)

ANTHROPIC_API = "https://api.anthropic.com"
BRANCH_PREFIX = "issue-to-pr/issue-"
BOT_LOGIN = "github-actions[bot]"
BOT_AUTHOR = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")
DEFAULT_PYTHON = "3.14"  # for repositories that do not say; a year old, so most packages have wheels for it
CONSOLE = "https://console.anthropic.com/"
SETTING = ("Settings → Actions → General → Workflow permissions → "
           "\"Allow GitHub Actions to create and approve pull requests\"")
TEST_REQUIREMENTS = ("requirements-dev.txt", "requirements_dev.txt", "dev-requirements.txt", "requirements-test.txt",
                     "requirements_test.txt", "requirements-tests.txt", "test-requirements.txt")
TEST_EXTRAS = ("test", "tests", "testing", "dev")
SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "build", "dist", ".tox", ".nox", "site-packages"}


# ---------------------------------------------------------------- configuration


@dataclass(frozen=True)
class Secrets:
    """The credentials, held in this object only. repr() never shows them.

    `claude_oauth_token` is the user's own token from `claude setup-token`, in their own repository
    secret; `openai_key` is their OpenAI API key. Each goes only to its own CLI's process, in that
    process's environment, and is never written, logged or posted.
    """

    anthropic_key: str = field(repr=False)
    github_token: str = field(repr=False)
    claude_oauth_token: str = field(default="", repr=False)
    openai_key: str = field(default="", repr=False)

    @property
    def all(self) -> tuple[str, ...]:
        return (self.anthropic_key, self.github_token, self.claude_oauth_token, self.openai_key)


def take_secrets(environ: MutableMapping[str, str] = os.environ) -> Secrets:
    """Read the key and the token and remove them (and their usual names) from the environment.

    After this, nothing this process starts can inherit them: git gets the token only in the
    header variables it is given, and Docker and the MCP servers never get either.
    """
    key = (environ.pop("ITP_ANTHROPIC_API_KEY", "") or "").strip()
    key_fallback = (environ.pop("ANTHROPIC_API_KEY", "") or "").strip()
    environ.pop("ANTHROPIC_AUTH_TOKEN", None)
    token = (environ.pop("ITP_GITHUB_TOKEN", "") or "").strip()
    token_fallback = (environ.pop("GITHUB_TOKEN", "") or "").strip()
    oauth = (environ.pop("ITP_CLAUDE_CODE_OAUTH_TOKEN", "") or "").strip()
    oauth_fallback = (environ.pop("CLAUDE_CODE_OAUTH_TOKEN", "") or "").strip()
    openai = (environ.pop("ITP_OPENAI_API_KEY", "") or "").strip()
    openai_fallback = (environ.pop("OPENAI_API_KEY", "") or "").strip()
    codex_fallback = (environ.pop("CODEX_API_KEY", "") or "").strip()
    environ.pop("GH_TOKEN", None)
    return Secrets(key or key_fallback, token or token_fallback, oauth or oauth_fallback,
                   openai or openai_fallback or codex_fallback)


@dataclass(frozen=True)
class Inputs:
    label: str = DEFAULT_LABEL
    model: str = DEFAULT_MODEL
    effort: str = DEFAULT_EFFORT
    max_usd: float = 0.50
    attempts: int = 3
    max_minutes: float = 20.0
    test_command: str = ""
    install_command: str = ""
    python_version: str = ""
    draft: bool = True
    engine: str = "api"
    readiness_min_score: int = DEFAULT_MINIMUM
    max_usd_month: float | None = None  # API billing: the monthly cap; None: none
    max_runs_day: int = 10  # plan billing: runs a day; 0: no cap
    max_revisions: int = 2  # /agent revise and reviews: revisions a pull request (each attempt counts)

    @property
    def model_name(self) -> str:
        return MODELS.get(self.model, self.model)

    @property
    def cli_model(self) -> str:
        """The model a CLI engine is given: a Claude model for claude-cli; for codex-cli, anything but a Claude one."""
        if self.engine == "codex-cli":
            return "" if self.model in MODELS else self.model
        return self.model


def read_inputs(environ: Mapping[str, str]) -> tuple[Inputs, list[str]]:
    """The action's inputs (action.yml passes them as ITP_* variables), and a sentence for each bad one."""
    def get(name: str, default: str) -> str:
        value = environ.get(name)
        return default if value is None or value.strip() == "" else value.strip()

    problems: list[str] = []
    label = get("ITP_LABEL", DEFAULT_LABEL)
    if label_problem(label):
        problems.append(f"the `label` input {label!r} is not a label name it can match safely")
    engine = get("ITP_ENGINE", "api").lower()
    if engine not in ENGINES:
        problems.append(f"the `engine` input is `{engine}`; it must be one of " + ", ".join(f"`{e}`" for e in ENGINES))
    model = get("ITP_MODEL", DEFAULT_MODEL).removeprefix("anthropic:")
    if engine == "codex-cli":
        if model not in MODELS and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$", model):
            problems.append(f"the `model` input `{model}` is not a model name codex can be given")
    elif model not in MODELS:
        problems.append(f"the `model` input is `{model}`; it must be one of " + ", ".join(f"`{m}`" for m in MODELS)
                        + " (the cost cap needs a known price)")
    effort = get("ITP_EFFORT", DEFAULT_EFFORT).lower()
    if effort not in EFFORTS:
        problems.append(f"the `effort` input is `{effort}`; it must be one of " + ", ".join(EFFORTS))

    def number(name: str, default: str, low: float, high: float, what: str) -> float:
        raw = get(name, default).removeprefix("$")
        try:
            value = float(raw)
        except ValueError:
            value = float("nan")
        if not low <= value <= high:
            problems.append(f"the `{what}` input is `{raw}`; it must be a number from {low:g} to {high:g}")
            return float(default)
        return value

    max_usd = number("ITP_MAX_USD", "0.50", 0.01, 50, "max-usd")
    attempts = int(number("ITP_ATTEMPTS", "3", 1, 5, "attempts"))
    max_minutes = number("ITP_MAX_MINUTES", "20", 1, 120, "max-minutes")
    test_command = get("ITP_TEST_COMMAND", "")
    install_command = get("ITP_INSTALL_COMMAND", "")
    for name, value in (("test-command", test_command), ("install-command", install_command)):
        if any(ord(c) < 32 for c in value):
            problems.append(f"the `{name}` input must be one line")
    python_version = get("ITP_PYTHON_VERSION", "")
    if python_version and not re.match(r"^3\.\d{1,2}$", python_version):
        problems.append(f"the `python-version` input is `{python_version}`; give a version such as 3.13")
    draft = get("ITP_DRAFT", "true").lower() not in ("false", "no", "0")
    readiness = int(number("ITP_READINESS_MIN_SCORE", str(DEFAULT_MINIMUM), 0, 100, "readiness-min-score"))
    month = get("ITP_MAX_USD_PER_MONTH", "")
    max_usd_month = number("ITP_MAX_USD_PER_MONTH", "1", 0.01, 100_000, "max-usd-per-month") if month else None
    max_runs_day = int(number("ITP_MAX_RUNS_PER_DAY", "10", 0, 1000, "max-runs-per-day"))
    max_revisions = int(number("ITP_MAX_REVISIONS", "2", 0, 10, "max-revisions"))
    return Inputs(label, model, effort, max_usd, attempts, max_minutes, test_command, install_command,
                  python_version, draft, engine if engine in ENGINES else "api", readiness, max_usd_month,
                  max_runs_day, max_revisions), problems


@dataclass(frozen=True)
class Context:
    """Where the run is: the event, the repository and the runner's paths, from GitHub's own variables."""

    repository: str  # owner/name
    event_name: str
    event: dict[str, Any]
    api_url: str = API
    server_url: str = "https://github.com"
    run_url: str = ""
    workdir: Path = Path(tempfile.gettempdir()) / "issue-to-pr"
    output_path: Path | None = None
    summary_path: Path | None = None
    anthropic_url: str = ANTHROPIC_API

    @property
    def owner(self) -> str:
        return self.repository.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.repository.split("/", 1)[-1]

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Context:
        event_path = environ.get("GITHUB_EVENT_PATH")
        event = json.loads(Path(event_path).read_text(encoding="utf-8")) if event_path and Path(event_path).is_file() else {}
        server = environ.get("GITHUB_SERVER_URL") or "https://github.com"
        repository = environ.get("GITHUB_REPOSITORY") or ""
        run_id = environ.get("GITHUB_RUN_ID")
        run_url = f"{server}/{repository}/actions/runs/{run_id}" if repository and run_id else ""
        temp = Path(environ.get("RUNNER_TEMP") or tempfile.gettempdir())

        def path(name: str) -> Path | None:
            return Path(environ[name]) if environ.get(name) else None

        return cls(repository=repository, event_name=environ.get("GITHUB_EVENT_NAME") or "", event=event,
                   api_url=environ.get("GITHUB_API_URL") or API, server_url=server, run_url=run_url,
                   workdir=temp / "issue-to-pr", output_path=path("GITHUB_OUTPUT"),
                   summary_path=path("GITHUB_STEP_SUMMARY"),
                   anthropic_url=(environ.get("ANTHROPIC_BASE_URL") or ANTHROPIC_API).rstrip("/"))


def route(event_name: str, event: dict[str, Any], label: str) -> str | None:
    """Why this event does not start a run, or None when it does."""
    if event_name != "issues" or event.get("action") != "labeled":
        return f"the event is `{event_name}` `{event.get('action', '')}`; a run starts on `issues` `labeled`"
    added = (event.get("label") or {}).get("name")
    if added != label:
        return f"the label added was {added!r}, not {label!r}"
    issue = event.get("issue") or {}
    if not issue.get("number"):
        return "the event has no issue"
    if "pull_request" in issue:
        return "a label on a pull request is not a trigger"
    if (event.get("sender") or {}).get("type") == "Bot":
        return "the label was added by a bot"
    return None


# ---------------------------------------------------------------- the repository: tests, install, Python


def _pyproject(root: Path) -> dict[str, Any]:
    try:
        return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return {}


def _has_test_files(root: Path, limit: int = 4000) -> bool:
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            seen += 1
            if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
                return True
            if seen > limit:
                return False
    return False


def detect_test_command(root: Path, given: str = "") -> tuple[str, str]:
    """The command that runs the repository's tests, and how it was chosen; ("", why) when there are none."""
    if given:
        return given, "from the workflow's `test-command`"
    pyproject = _pyproject(root)
    configured = (
        "pytest" in (pyproject.get("tool") or {})
        or (root / "pytest.ini").is_file()
        or (root / "conftest.py").is_file()
        or any((root / f).is_file() and marker in (root / f).read_text(encoding="utf-8", errors="replace")
               for f, marker in (("tox.ini", "[pytest]"), ("setup.cfg", "[tool:pytest]")))
    )
    if configured or _has_test_files(root):
        return "python -m pytest", "found in the repository"
    return "", ("there are no Python tests in the repository (no pytest configuration and no test_*.py files). "
                "issue-to-pr only proposes a fix it can check with the repository's own tests; if they run another "
                "way, set `test-command` in the workflow")


def detect_install_command(root: Path, given: str = "") -> tuple[str, str]:
    """How the sandbox installs the repository and its test dependencies, and how that was chosen."""
    if given:
        return given, "from the workflow's `install-command`"
    parts = [f"pip install --no-cache-dir -r {name}" for name in ("requirements.txt", *TEST_REQUIREMENTS)
             if (root / name).is_file()]
    pyproject = _pyproject(root)
    installable = "project" in pyproject or "build-system" in pyproject or (root / "setup.py").is_file() \
        or (root / "setup.cfg").is_file()
    if installable:
        extras = [e for e in TEST_EXTRAS if e in ((pyproject.get("project") or {}).get("optional-dependencies") or {})]
        groups = [g for g in TEST_EXTRAS if g in (pyproject.get("dependency-groups") or {})]
        target = "'.[" + ",".join(extras) + "]'" if extras else "."
        parts.append(f"pip install --no-cache-dir -e {target}" + "".join(f" --group {g}" for g in groups))
    if not parts:
        return "true", "nothing to install was found; pytest is in the sandbox already"
    return " && ".join(parts), "found in the repository"


def detect_python(root: Path, given: str = "") -> tuple[str, str]:
    """The Python version of the sandbox's image (python:<version>-slim-trixie), and how it was chosen."""
    if given:
        return given, "from the workflow's `python-version`"
    pinned = root / ".python-version"
    if pinned.is_file():
        m = re.match(r"^\s*(3\.\d{1,2})", pinned.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1), "from .python-version"
    requires = str((_pyproject(root).get("project") or {}).get("requires-python") or "")
    m = re.search(r"<\s*3\.(\d{1,2})", requires)
    if m and int(m.group(1)) - 1 < int(DEFAULT_PYTHON.split(".")[1]):
        return f"3.{int(m.group(1)) - 1}", f"the newest that requires-python ({requires}) allows"
    return DEFAULT_PYTHON, "the default"


# ---------------------------------------------------------------- the key


def _api_message(exc: BaseException) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error") if isinstance(body.get("error"), dict) else body
        if error.get("message"):
            return str(error["message"])
    return str(getattr(exc, "message", "") or exc)


def anthropic_sentence(exc: BaseException, model: str = "") -> str | None:
    """Anthropic's error, said plainly, or None if it is not one of Anthropic's."""
    import anthropic

    exc = root_cause(exc)
    message = _api_message(exc)[:300]
    status = getattr(exc, "status_code", None)
    if isinstance(exc, anthropic.AuthenticationError):
        return (f"Anthropic rejected the key in the `{SECRET}` secret (401: {message}). Put a current API key "
                f"from {CONSOLE} in the secret, then add the label again")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return f"Anthropic refused this key permission for the request (403: {message})"
    if isinstance(exc, anthropic.BadRequestError) and "credit balance" in message.lower():
        return (f"the Anthropic account behind the key has no credit left (\"{message}\"). Add credit at "
                f"{CONSOLE}settings/billing, then add the label again")
    if isinstance(exc, anthropic.RateLimitError):
        return ("Anthropic is rate-limiting this key (429) and the retries ran out. Add the label again in a "
                "minute or two")
    if isinstance(exc, anthropic.NotFoundError):
        return f"Anthropic does not offer `{model}` to this key (404: {message})"
    if isinstance(exc, anthropic.OverloadedError) or status == 529:
        return "Anthropic's API is overloaded (529) and the retries ran out. Add the label again in a few minutes"
    if isinstance(exc, anthropic.APIStatusError):
        return f"Anthropic's API answered {status}: {message}"
    if isinstance(exc, anthropic.APIConnectionError):
        return f"the runner could not reach Anthropic's API ({type(exc).__name__}: {message[:200]})"
    return None


def check_key(client: Any, model: str) -> str | None:
    """Ask Anthropic for its model list with the key: it costs nothing, and proves the key works. None when it does."""
    try:
        page = client.models.list(limit=1000)
    except Exception as exc:  # noqa: BLE001 - every failure becomes a sentence for the issue
        return anthropic_sentence(exc, model) or f"checking the key with Anthropic failed ({type(exc).__name__})"
    ids = [getattr(m, "id", "") for m in getattr(page, "data", []) or []]
    if ids and model not in ids and not getattr(page, "has_more", False):
        return (f"the key works, but Anthropic does not list `{model}` for it, so the run would fail. "
                f"Choose another `model` in the workflow")
    return None


def anthropic_client(key: str, base_url: str) -> Any:
    import anthropic

    return anthropic.Anthropic(api_key=key, base_url=base_url, max_retries=2, timeout=600.0)


# ---------------------------------------------------------------- output that cannot carry a secret


class Redactor:
    """Replaces each secret, and the forms it takes in a git header, with ***."""

    def __init__(self, *values: str) -> None:
        forms: set[str] = set()
        for value in values:
            if value and len(value) >= 6:
                forms.add(value)
                forms.add(base64.b64encode(f"x-access-token:{value}".encode()).decode())
        self._forms = sorted(forms, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for form in self._forms:
            text = text.replace(form, "***")
        return text


def _command_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


class Log:
    """Lines for the Actions log, redacted, with workflow commands switched off while untrusted text may pass."""

    def __init__(self, redact: Redactor, stream: TextIO | None = None, commands: bool = True) -> None:
        self.redact = redact
        self.stream = stream or sys.stdout
        self.commands = commands  # False in a terminal (watch mode): no GitHub workflow commands at all
        self._token = pysecrets.token_hex(16)
        self._paused = False

    def line(self, text: str = "") -> None:
        print(self.redact(text), file=self.stream, flush=True)

    def pause_commands(self) -> None:
        if self.commands and not self._paused:
            print(f"::stop-commands::{self._token}", file=self.stream, flush=True)
            self._paused = True

    def resume_commands(self) -> None:
        if self._paused:
            print(f"::{self._token}::", file=self.stream, flush=True)
            self._paused = False

    def annotate(self, level: str, text: str) -> None:
        if not self.commands:
            print(self.redact(text), file=self.stream, flush=True)
            return
        self.resume_commands()
        print(f"::{level} title=issue-to-pr::{_command_data(self.redact(text))}", file=self.stream, flush=True)


# ---------------------------------------------------------------- the run


@dataclass(frozen=True)
class LocalEngine:
    """A CLI engine's settings in local mode, from the command line."""

    billing: str = "auto"
    binary: str | None = None


@dataclass
class Result:
    # ignored | not_started | not_ready | capped | skipped | pull_request | branch_pushed | commented | error
    status: str
    exit_code: int = 0
    url: str = ""
    run_id: str = ""
    cost_usd: float | None = None
    reason: str = ""
    summary: str = ""
    kind: str = ""  # for an error: auth | rate_limit | usage_limit | billing | overloaded | ... (the watcher backs off)


def failure_kind(exc: BaseException) -> str:
    """What kind of failure stopped the run, for the watcher's back-off; "" when it is none of the known kinds."""
    import anthropic

    cause = root_cause(exc)
    if isinstance(cause, EngineError):
        return cause.kind
    if isinstance(cause, anthropic.RateLimitError):
        return "rate_limit"
    if isinstance(cause, anthropic.AuthenticationError):
        return "auth"
    if isinstance(cause, anthropic.OverloadedError) or getattr(cause, "status_code", None) == 529:
        return "overloaded"
    if isinstance(cause, anthropic.BadRequestError) and "credit balance" in _api_message(cause).lower():
        return "billing"
    return ""


def _money(value: float | None) -> str:
    return f"${value:.4f}" if value is not None else "not known"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


class ActionRun:
    """One workflow run on one labelled issue."""

    def __init__(
        self,
        ctx: Context,
        inputs: Inputs,
        secrets: Secrets,
        problems: list[str] | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        make_anthropic: Callable[[str, str], Any] = anthropic_client,
        make_llm: Callable[[Any, str], Any] | None = None,
        docker_probe: Callable[[], tuple[bool, str]] = docker_status,
        solve: Callable[..., Any] = solve_issue,
        stream: TextIO | None = None,
        make_engine: Callable[[EngineConfig], CliEngine] = CliEngine,
        should_stop: Callable[[], bool] | None = None,
        origin: str = "",
        commands: bool = True,
        labelled: bool = True,
        local_engine: LocalEngine | None = None,
        ledger: Ledger | None = None,
    ) -> None:
        self.ctx, self.inputs, self.secrets = ctx, inputs, secrets
        self.problems = list(problems or [])
        self.transport = transport
        self.make_anthropic = make_anthropic
        self.make_llm = make_llm or self._anthropic_llm
        self.docker_probe = docker_probe
        self.solve = solve
        self.make_engine = make_engine
        self.engine: CliEngine | None = None
        self.redact = Redactor(*secrets.all)
        self.log = Log(self.redact, stream, commands=commands)
        # Local mode (`issue-to-pr watch`, `issue-to-pr run <issue URL>`): where the run is, Ctrl-C, whether a
        # label started it, and the CLI engine's settings from the person's own shell rather than from inputs.
        self.should_stop = should_stop
        self.origin = origin
        self.labelled = labelled
        self.local_engine = local_engine
        self.readiness: Readiness | None = None
        self.forced_by: str | None = None
        self.ledger = ledger  # None: in the Action, the markers in this repository's own comments
        self.run_cap = inputs.max_usd
        self.guard_summary = ""
        self.anthropic: Any = None
        self.record: dict[str, Any] = {}  # the verdict record of the pull request it opened or revised
        self.trigger: Trigger = Trigger("label")
        self.gh: GitHub | None = None
        self.store: RunStore | None = None
        self.run_id = ""
        self.patch = ""
        self.spent = 0.0
        self.issue_number = int((ctx.event.get("issue") or {}).get("number") or 0)

    # -- small helpers

    @staticmethod
    def _anthropic_llm(client: Any, model: str) -> Any:
        from ..llm.anthropic_llm import AnthropicLLM

        return AnthropicLLM(model, client=client)

    @property
    def label(self) -> str:
        return self.inputs.label

    def comment(self, body: str) -> None:
        assert self.gh is not None
        self.gh.comment(self.issue_number, body)

    def _workflow_line(self) -> str:
        if self.ctx.run_url:
            return f"Workflow run: {self.ctx.run_url}"
        return f"Run by {self.origin}." if self.origin else ""

    def describe(self, exc: BaseException) -> str:
        cause = root_cause(exc)
        if isinstance(cause, EngineError):
            return cause.sentence.rstrip(".")
        return anthropic_sentence(exc, self.inputs.model) or friendly_error(exc).rstrip(".")

    def _label_removed(self, again: str = "") -> str:
        return f"The `{self.label}` label has been removed{again}." if self.labelled else ""

    def not_started(self, why: str, exit_code: int = 1) -> Result:
        paragraphs = [f"issue-to-pr did not start on this issue: {why}.", self._workflow_line(),
                      self._label_removed("; add it again once this is fixed")]
        body = "\n\n".join(p for p in paragraphs if p)
        self.comment(body)
        self.log.line(f"not started: {why}")
        return Result("not_started", exit_code, reason=why, summary=body)

    def on_event(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "setup":
            self.log.line(f"  setup   {data.get('name')}: {data.get('summary')}")
        elif kind == "model":
            cost = data.get("cost_usd")
            self.spent += cost or 0.0
            self.log.line(f"  [{data['seq']:>3}] model   {data.get('summary')}  ({data.get('input_tokens')} in / "
                          f"{data.get('output_tokens')} out, {_money(cost)}; {_money(self.spent)} of "
                          f"${self.inputs.max_usd:.2f} so far)")
        elif kind == "tool":
            flag = "!" if data.get("is_error") else " "
            args = json.dumps(data.get("arguments") or {}, ensure_ascii=False)[:100]
            self.log.line(f"  [{data['seq']:>3}] tool {flag} {data.get('name')} {args}")
        elif kind == "verify":
            self.log.line(f"  [{data['seq']:>3}] verify  attempt {data.get('attempt')}: {data.get('summary')}")
        elif kind == "control":
            self.log.line(f"  [{data['seq']:>3}] {data.get('name')}")

    # -- the run

    def run(self) -> Result:
        self.log.line(f"issue-to-pr {__version__}, " + (f"run by {self.origin}" if self.origin else "the GitHub Action"))
        # From here on text from the event (a label's name, the issue), the model's words and tool output can
        # reach the log, so workflow commands stay off until this module's own annotations at the end.
        self.log.pause_commands()
        self.trigger = classify(self.ctx.event_name, self.ctx.event, self.label, BOT_LOGIN, BRANCH_PREFIX)
        if self.trigger.kind == "ignored":
            self.log.line(f"Nothing to do: {self.trigger.why}.")
            return Result("ignored", 0, reason=self.trigger.why)
        if self.trigger.kind != "label":
            self.labelled = False  # a comment, a review or a CI failure started it: no label to remove
        if not self.secrets.github_token or not self.ctx.repository:
            self.log.annotate("error", "No GitHub token or repository: the action must run in a workflow, with "
                                       "github-token left at its default.")
            return Result("error", 1, reason="no GitHub token")
        client = new_client(self.transport, base_url=self.ctx.api_url)
        self.gh = GitHub(self.ctx.owner, self.ctx.name, self.secrets.github_token, client, redact=self.redact)
        result = Result("error", 1)
        try:
            result = revise(self, self.trigger) if self.trigger.kind in ("revise", "ci") else self._run()
        except Exception as exc:  # noqa: BLE001 - the issue is told, whatever went wrong
            sentence = self.describe(exc)
            self.log.line(f"stopped on an error: {sentence}")
            result = self._stopped_on_error(sentence, failure_kind(exc))
        finally:
            try:
                if self.labelled:
                    self.gh.remove_label(self.issue_number, self.label)
            except Exception as exc:  # noqa: BLE001 - nothing else to do about it
                self.log.line(f"could not remove the label: {type(exc).__name__}")
            self._write_artifact(result)
            if self.run_id and self.ledger is not None:
                try:
                    self.ledger.record(self._entry(result.cost_usd if result.cost_usd is not None else self.spent))
                except OSError as exc:
                    self.log.line(f"could not record the run in the ledger: {exc}")
            client.close()
        result.run_id = result.run_id or self.run_id
        return result

    def _stopped_on_error(self, sentence: str, kind: str = "") -> Result:
        run = self.store.run(self.run_id) if self.store and self.run_id else None
        # The run's own total when it got that far, else what the model calls reported as they happened.
        stored = run.get("cost_usd") if run else None
        cost = stored if stored is not None else self.spent
        lines = [f"issue-to-pr stopped without a pull request: {sentence}.", ""]
        if run is not None and self.engine is None:
            lines += [f"Cost on your Anthropic key: {_money(cost)} (model `{self.inputs.model}`).", ""]
        elif run is not None and not self._plan:
            lines += [f"Cost: {_money(cost)} (engine `{self.inputs.engine}`, model `{self._model}`).", ""]
        if self.ctx.run_url:
            lines += [self._workflow_line(), ""]
        lines.append(" ".join(x for x in ("No pull request was opened.", self._label_removed()) if x))
        if run is not None:
            lines += ["", marker(self._entry(cost))]
        body = "\n".join(lines)
        try:
            self.comment(body)
        except Exception as exc:  # noqa: BLE001 - the log still says what happened
            self.log.line(f"could not comment on the issue: {type(exc).__name__}")
        return Result("error", 1, run_id=self.run_id, cost_usd=cost, reason=sentence, summary=body, kind=kind)

    def _run(self) -> Result:
        assert self.gh is not None
        ctx, inputs, number = self.ctx, self.inputs, self.issue_number
        title = (ctx.event.get("issue") or {}).get("title") or ""
        self.log.line(f"Issue #{number} in {ctx.repository}: {title}")
        why_not = self._preflight_engine()
        if why_not is not None:
            return why_not
        data = self.gh.issue(number)
        sender = (ctx.event.get("sender") or {}).get("login") or ""
        found = blockers(data, self.gh.timeline(number), ctx.repository, BOT_LOGIN, also_ok=(sender,))
        if found:
            body = skip_comment(found, self.label if self.labelled else None)
            self.comment(body)
            self.log.line("not started: " + "; and ".join(b.sentence for b in found))
            return Result("skipped", 0, reason="; ".join(b.sentence for b in found), summary=body)
        why_not = self._preflight_spend()
        if why_not is not None:
            return why_not
        client = self.anthropic

        info = self.gh.repository()
        default_branch = info.get("default_branch") or "main"
        event_issue = ctx.event.get("issue") or {}
        snapshot = Job(ctx.owner, ctx.name, number, installation_id=0, trigger="label", requested_by=sender,
                       requested_at=event_issue.get("updated_at") or "", title=event_issue.get("title") or "",
                       body=event_issue.get("body") or "")
        raw_comments = self.gh.comments(number)
        issue = issue_from_github({**data, "number": number}, raw_comments, snapshot=snapshot)

        ctx.workdir.mkdir(parents=True, exist_ok=True)
        self.store = RunStore(ctx.workdir / "runs.sqlite3")
        git_env = _git_env(self.secrets.github_token, ctx.server_url)
        with tempfile.TemporaryDirectory(prefix="itp-clone-", dir=ctx.workdir) as tmp:
            clone = Path(tmp) / "repo"
            self.log.line(f"Cloning {ctx.repository} at {default_branch}")
            _git(Path(tmp), "clone", "--quiet", "--depth", "1", "--branch", default_branch, info["clone_url"], str(clone),
                 env=git_env)
            test_cmd, test_how = detect_test_command(clone, inputs.test_command)
            if not test_cmd:
                return self.not_started(test_how)
            install_cmd, install_how = detect_install_command(clone, inputs.install_command)
            python, python_how = detect_python(clone, inputs.python_version)
            self.log.line(f"Tests: {test_cmd} ({test_how}); install: {install_cmd} ({install_how}); "
                          f"Python {python} ({python_how})")
            if inputs.readiness_min_score > 0:
                not_ready = self._readiness(issue, clone, raw_comments, data.get("labels") or [])
                if not_ready is not None:
                    return not_ready
            self.run_id = self.store.start_run(repository=ctx.repository, issue_number=number, issue_title=issue.title,
                                               base_commit="", provider=self._provider, model=self._model)
            if self.readiness is not None:
                self.store.merge_result(self.run_id, {"readiness": self.readiness.to_json(), "forced": self.forced_by})
            self.comment(self._start_text(test_cmd, test_how, python))
            budget = self.budget()
            if self.engine is None:
                self.log.line(f"Model {inputs.model}, effort {inputs.effort}; cap ${inputs.max_usd:.2f}; "
                              f"{inputs.attempts} attempts; {inputs.max_minutes:g} minutes")
            else:
                self.log.line(f"Engine {inputs.engine}, model {self._model}; {inputs.attempts} attempts; "
                              f"{inputs.max_minutes:g} minutes")
            llm = self.make_llm(client, inputs.model) if self.engine is None else None
            try:
                outcome: Outcome = asyncio.run(self.solve(
                    repo=clone, issue=issue, llm=llm, engine=self.engine, store=self.store,
                    repository=ctx.repository, budget=budget, test_cmd=test_cmd, install_cmd=install_cmd,
                    base_image=f"python:{python}-slim-trixie", effort=inputs.effort, on_event=self.on_event,
                    run_id=self.run_id, describe_error=self.describe,
                    **({"should_stop": self.should_stop} if self.should_stop is not None else {}),
                ))
            except Exception as exc:  # noqa: BLE001 - said on the issue as a sentence
                sentence = self.describe(exc)
                self.log.line(f"stopped on an error: {sentence}")
                return self._stopped_on_error(sentence, failure_kind(exc))
            self.patch = outcome.patch
            facts = {"test_cmd": test_cmd, "test_how": test_how, "install_cmd": install_cmd, "python": python}
            if outcome.ready_for_pr:
                return self._publish(clone, outcome, issue.title, default_branch, git_env, facts)
            return self._report_failure(outcome, facts)

    # -- before anything is spent: the month's dollars, the day's plan runs

    @property
    def _billing_kind(self) -> str:
        return "plan" if self._plan else "api"

    def _entry(self, cost: float | None) -> Entry:
        kind = self._billing_kind
        return Entry(at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), repository=self.ctx.repository,
                     issue=self.issue_number, engine=self.inputs.engine, billing=kind,
                     usd=round(cost, 6) if kind == "api" and cost is not None else None)

    def ledger_marker(self, cost: float | None) -> str:
        """This run's hidden record for the cap to count, to be kept in a comment the workflow's bot writes."""
        return marker(self._entry(cost))

    def _guard(self) -> Result | None:
        """Stop before the key check, the clone or any model call when this month's dollars or today's plan runs are
        used up; otherwise lower this run's cap to what is left of the month."""
        i, kind = self.inputs, self._billing_kind
        if not ((kind == "api" and i.max_usd_month is not None) or (kind == "plan" and i.max_runs_day)):
            return None
        local = bool(self.origin)
        guard = Guard(i.max_usd_month, i.max_runs_day,
                      month_setting="--max-usd-per-month" if local else "max-usd-per-month",
                      day_setting="--max-runs-per-day" if local else "max-runs-per-day")
        now = datetime.now(UTC)
        assert self.gh is not None
        ledger = self.ledger or CommentLedger(self.gh, BOT_LOGIN)
        try:
            entries = ledger.entries(month_start(now))
        except Exception as exc:  # noqa: BLE001 - a cap that cannot be checked does not let the run through
            return self.not_started(f"it could not read this month's spend to check the cap ({type(exc).__name__}: "
                                    f"{str(exc)[:160]}); it reads issue-to-pr's own comments in this repository")
        decision = guard.check(entries, billing=kind, per_run_usd=i.max_usd, now=now)
        if not decision.allowed:
            body = "\n\n".join(x for x in (f"issue-to-pr did not start on this issue: {decision.why}.",
                                            self._workflow_line(), self._label_removed()) if x)
            self.comment(body)
            self.log.line(f"not started: {decision.why}")
            return Result("capped", 0, reason=decision.why, summary=body)
        self.run_cap = decision.per_run_usd
        self.guard_summary = decision.summary
        if decision.summary:
            self.log.line(f"Guard: {decision.summary}")
        return None

    # -- before anything is spent: is the issue ready for an agent?

    def _readiness(self, issue: Any, clone: Path, comments: list[dict[str, Any]],
                   labels: list[dict[str, Any]]) -> Result | None:
        """Score the issue with no model; when it is not ready and no maintainer forced it, say what is missing."""
        minimum = self.inputs.readiness_min_score
        self.readiness = assess(issue, clone, tests_found=True, minimum=minimum)
        self.forced_by = forced(comments, labels, self.label)
        verdict = "ready" if self.readiness.ready else "not ready"
        self.log.line(f"Readiness: {self.readiness.score} of 100, {verdict} (a run needs {minimum})"
                      + (f"; run anyway: {self.forced_by}" if self.forced_by and not self.readiness.ready else ""))
        if self.readiness.ready or self.forced_by:
            return None
        body = not_ready_comment(self.readiness, label=self.label if self.labelled else None, minimum=minimum)
        self.comment(body)
        missing = ", ".join(c.key for c in self.readiness.criteria if not c.passed)
        return Result("not_ready", 0, reason=f"not ready for an agent ({self.readiness.score} of 100; missing: {missing})",
                      summary=body)

    # -- the checks every run makes before it spends anything

    def _preflight_engine(self) -> Result | None:
        """The inputs, the credential for the engine, and Docker; a Result when the run cannot start."""
        inputs = self.inputs
        if self.problems:
            return self.not_started("; ".join(self.problems))
        if inputs.engine == "api":
            if not self.secrets.anthropic_key and self.origin:
                return self.not_started("there is no Anthropic key: set ANTHROPIC_API_KEY where the watcher runs, or "
                                        "choose `--engine claude-cli` or `--engine codex-cli` to use your own CLI")
            if not self.secrets.anthropic_key:
                return self.not_started(
                    f"there is no Anthropic key. Add your key as the repository secret `{SECRET}` (Settings → Secrets "
                    f"and variables → Actions) and pass it to the action as `anthropic-api-key: ${{{{ secrets.{SECRET} }}}}`")
        else:
            why = self._prepare_engine()
            if why:
                return self.not_started(why)
        docker_ok, docker_detail = self.docker_probe()
        if not docker_ok:
            return self.not_started(f"the runner has no Docker ({docker_detail}); run it on `ubuntu-latest`")
        return None

    def _preflight_spend(self) -> Result | None:
        """The month's and the day's caps, then the key, checked with Anthropic for free; a Result when it stops."""
        capped = self._guard()
        if capped is not None:
            return capped
        if self.engine is None or (self.engine.billing is not None and self.engine.config.name == "claude-cli"
                                   and self.engine.billing.route == "api"):
            self.anthropic = self.make_anthropic(self.secrets.anthropic_key, self.ctx.anthropic_url)
            self.log.line(f"Checking the key with Anthropic ({self.ctx.anthropic_url}/v1/models, free)")
            problem = check_key(self.anthropic, self.inputs.model)
            if problem:
                return self.not_started(problem)
        return None

    def prepare_for_run(self) -> Result | None:
        """For a revision: every check a first run makes, but the duplicate check (the open pull request is ours)."""
        return self._preflight_engine() or self._preflight_spend()

    # Named helpers the revision flow (revise.py) shares with the first run.

    @property
    def provider(self) -> str:
        return self._provider

    @property
    def model(self) -> str:
        return self._model

    @property
    def spec(self) -> str:
        return self._spec

    def where_line(self) -> str:
        return self._workflow_line()

    def llm_for_run(self) -> Any:
        return self.make_llm(self.anthropic, self.inputs.model) if self.engine is None else None

    def budget(self) -> Budget:
        i = self.inputs
        return Budget(max_usd=self.run_cap, max_seconds=i.max_minutes * 60, max_attempts=i.attempts, stop_before_cap=True)

    def why_stopped(self, outcome: Outcome) -> str:
        return self._why_stopped(outcome)

    def cost_text(self, outcome: Outcome) -> str:
        return self._cost_line(outcome).replace("**", "")

    def verdict_record(self, clone: Path, outcome: Outcome, *, base: str, head: str, test_cmd: str, install_cmd: str,
                       python: str) -> dict[str, Any]:
        """The verdict as a machine-readable record for the pull request's description (attest.py); empty when it
        cannot be made, since by then the branch is pushed and a pull request without a record beats none."""
        try:
            return attest_record(check=outcome.checks[-1], base=base, head=head, diff=change_diff(clone, base, head),
                                 test_cmd=test_cmd, install_cmd=install_cmd, python=python,
                                 run_id=outcome.result.run_id, engine=self.inputs.engine, model=self._model)
        except Exception as exc:  # noqa: BLE001 - the pull request is still opened, and the log says why not
            self.log.line(f"could not write the verdict record: {type(exc).__name__}: {str(exc)[:200]}")
            return {}

    def verdict_line(self, outcome: Outcome) -> str:
        if outcome.review:
            return ("**Runner's verdict: verified, needs review.** The fix passes the runner's check, but it changes "
                    "existing tests; read them below before merging.")
        return ("**Runner's verdict: verified.** The new test failed before the change and passes after it, and "
                "the whole suite has no new failures, checked by the runner in a fresh container, not taken from "
                "the model.")

    # -- the engine

    def _prepare_engine(self) -> str | None:
        """Set up a CLI engine from the inputs; a sentence saying why it cannot run, or None."""
        i, s = self.inputs, self.secrets
        if self.local_engine is not None:
            # On the person's own machine: their own shell's keys and sign-in, decided by the CLI's own rules.
            config = EngineConfig(i.engine, binary=self.local_engine.binary, model=i.cli_model,
                                  billing=self.local_engine.billing, ci=False)
        elif i.engine == "claude-cli":
            if s.claude_oauth_token:
                config = EngineConfig("claude-cli", model=i.cli_model, billing="plan", oauth_token=s.claude_oauth_token,
                                      ci=True)
            elif s.anthropic_key:
                config = EngineConfig("claude-cli", model=i.cli_model, billing="api", api_key=s.anthropic_key, ci=True)
            else:
                return ("the `claude-cli` engine has no credential. Pass your own token from `claude setup-token` as "
                        "`claude_code_oauth_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}`, or an API key as "
                        f"`anthropic-api-key: ${{{{ secrets.{SECRET} }}}}`")
        else:
            config = EngineConfig("codex-cli", model=i.cli_model, billing="auto", api_key=s.openai_key, ci=True)
        self.engine = self.make_engine(config)
        billing = self.engine.prepare()
        if billing.problem:
            return billing.problem
        if not self.engine.binary():
            return not_installed(i.engine).sentence
        self.log.line(f"Engine {i.engine}: {billing.sentence}")
        return None

    @property
    def _provider(self) -> str:
        return "anthropic" if self.engine is None else self.engine.provider

    @property
    def _model(self) -> str:
        return self.inputs.model if self.engine is None else self.engine.model

    @property
    def _spec(self) -> str:
        return f"anthropic:{self.inputs.model}" if self.engine is None else self.engine.spec

    @property
    def _plan(self) -> bool:
        return bool(self.engine and self.engine.billing and self.engine.billing.plan)

    # -- what the issue is told

    def _start_text(self, test_cmd: str, test_how: str, python: str) -> str:
        i = self.inputs
        if self.engine is None:
            month = f" ({self.guard_summary})" if self.guard_summary else ""
            how = [f"- Model: {i.model_name} (`{i.model}`), effort `{i.effort}`",
                   f"- Cost cap: ${self.run_cap:.2f} on your Anthropic key{month}; the run stops before a model call "
                   "would pass it"]
        else:
            billing = self.engine.billing
            how = [f"- Engine: `{i.engine}`, the official CLI, run headless with only issue-to-pr's tools; model "
                   f"`{self._model}`",
                   f"- Billing: {billing.sentence if billing else 'not known'}"]
            month = f" ({self.guard_summary})" if self.guard_summary else ""
            if billing is not None and billing.route == "api" and i.engine == "claude-cli":
                how.append(f"- Cost cap: ${self.run_cap:.2f} on your Anthropic key{month}")
            elif self._plan:
                how.append(f"- Limits: {i.attempts} attempts and {i.max_minutes:g} minutes; no dollar cap, since a plan "
                           f"is not billed per token{month}")
        lines = [
            "issue-to-pr started on this issue.",
            "",
            *how,
            f"- Tests: `{test_cmd}` ({test_how}), with Python {python}",
            *([f"- Ready for an agent: {self.readiness.score} of 100"
               + (f"; below {self.readiness.minimum}, run anyway: {self.forced_by}" if not self.readiness.ready else "")]
              if self.readiness is not None else []),
            "- Sandbox: a Docker container on this workflow's runner, with no network and no token",
        ]
        if self.ctx.run_url:
            lines.append(f"- Workflow run: {self.ctx.run_url}")
        elif self.origin:
            lines.append(f"- Where: {self.origin}, one run at a time")
        lines += ["", (f"It opens a pull request from the branch `{BRANCH_PREFIX}{self.issue_number}` only if the fix "
                       "passes the runner's own check, and comments here either way.")]
        return "\n".join(lines)

    def _cost_line(self, outcome: Outcome) -> str:
        u, i = outcome.result.usage, self.inputs
        prompt = u.input_tokens + u.cache_read_tokens + u.cache_write_tokens
        cached = f", {u.cache_read_tokens:,} of them read from the cache" if u.cache_read_tokens else ""
        tokens = f"{_plural(prompt, 'input token')}{cached} and {_plural(u.output_tokens, 'output token')}"
        if self.engine is None:
            return (f"**Cost on your Anthropic key:** {_money(u.cost_usd)} for {tokens} · {i.model_name} (`{i.model}`), "
                    f"effort `{i.effort}` · cap ${i.max_usd:.2f}")
        engine = f"engine `{i.engine}`, model `{self._model}`"
        if self._plan:
            return (f"**Billed to your plan:** usage limits, not per token, for {tokens} · {engine}")
        vendor = "Anthropic" if i.engine == "claude-cli" else "OpenAI"
        estimate = " (the CLI's own estimate)" if i.engine == "claude-cli" and u.cost_usd is not None else ""
        cap = f" · cap ${i.max_usd:.2f}" if i.engine == "claude-cli" else ""
        return f"**Cost on your {vendor} key:** {_money(u.cost_usd)}{estimate} for {tokens} · {engine}{cap}"

    def _tests_line(self, outcome: Outcome, facts: dict[str, str]) -> str:
        check = outcome.checks[-1] if outcome.checks else {}
        repro = check.get("reproducing_test")
        what = f"the reproducing test `{repro}`, then the whole suite" if repro else "the whole suite"
        return (f"**Tests run:** `{facts['test_cmd']}` ({facts['test_how']}): {what}, in a fresh container with "
                f"no network")

    def _publish(self, clone: Path, outcome: Outcome, title: str, default_branch: str, git_env: dict[str, str],
                 facts: dict[str, str]) -> Result:
        assert self.gh is not None and self.store is not None
        number, i = self.issue_number, self.inputs
        branch = f"{BRANCH_PREFIX}{number}"
        message = [pr_title(number, title), f"Verified by issue-to-pr run {outcome.result.run_id}."
                   + (f" Workflow run: {self.ctx.run_url}" if self.ctx.run_url else "")]
        self.log.line(f"Verified. Pushing the branch {branch}")
        push_fix(clone, branch=branch, default_branch=default_branch, patch=outcome.patch, message=message,
                 author=BOT_AUTHOR, env=git_env)
        head_commit = _git(clone, "rev-parse", "HEAD", env=git_env).strip()
        self.record = self.verdict_record(clone, outcome, base=outcome.base_commit, head=head_commit,
                                          test_cmd=facts["test_cmd"], install_cmd=facts.get("install_cmd", ""),
                                          python=facts.get("python", ""))
        review = outcome.review
        verdict = self.verdict_line(outcome)
        extra = [self._tests_line(outcome, facts), "", self._cost_line(outcome)]
        if self.ctx.run_url:
            extra += ["", f"**Workflow run:** {self.ctx.run_url}"]
        body = pr_body(number=number, issue_title=title, outcome=outcome, model=self._spec,
                       max_attempts=i.attempts,
                       note=("Opened by issue-to-pr, a GitHub Action in this repository's own workflow, as a "
                             + ("draft. " if i.draft else "pull request. ") + "A person reviews and merges."),
                       lead=[verdict], extra=extra)
        body = with_record(body, self.record) if self.record else body
        try:
            pr = self.gh.open_pull_request(head=branch, base=default_branch, title=pr_title(number, title), body=body,
                                           draft=i.draft)
        except GitHubError as exc:
            if exc.status != 403:
                raise
            compare = f"{self.ctx.server_url}/{self.ctx.repository}/compare/{default_branch}...{branch}?expand=1"
            text = "\n".join([
                (f"issue-to-pr has a verified fix on the branch `{branch}`, but GitHub did not let this workflow "
                 f"open the pull request ({exc.message or '403'})."),
                "",
                (f"Turn on {SETTING} for this repository (an organisation may also have to allow it), then add "
                 f"the `{self.label}` label again. Or open the pull request yourself: {compare}"),
                "",
                self._cost_line(outcome).replace("**", ""),
                *(["", self._workflow_line()] if self.ctx.run_url else []),
                "", marker(self._entry(outcome.result.usage.cost_usd)),
            ])
            self.comment(text)
            self.log.line("The pull request was refused (403): " + (exc.message or ""))
            return Result("branch_pushed", 1, url=compare, run_id=outcome.result.run_id,
                          cost_usd=outcome.result.usage.cost_usd, reason="pull requests from Actions are not allowed",
                          summary=text)
        url = pr.get("html_url") or ""
        self.store.finish_run(outcome.result.run_id, pr_url=url, status="resolved")
        kind = "draft pull request" if i.draft and not pr.get("draft_refused") else "pull request"
        lines = [f"issue-to-pr opened a {kind} with a verified fix: {url}", ""]
        if pr.get("draft_refused"):
            lines += [("GitHub does not offer draft pull requests on this repository's plan, so it is an ordinary "
                       "one. Please review it before merging."), ""]
        if review:
            lines += [f"It needs a careful review before merging. {describe(review)}", ""]
        flags = (outcome.checks[-1].get("flags") or []) if outcome.checks else []
        if flags:
            lines += [f"Review flags: {describe_flags(flags)}; they are listed at the top of the pull request.", ""]
        lines += [self._cost_line(outcome).replace("**", "")]
        if self.ctx.run_url:
            lines += ["", self._workflow_line()]
        if self.labelled:
            lines += ["", self._label_removed()]
        lines += ["", marker(self._entry(outcome.result.usage.cost_usd))]
        text = "\n".join(lines)
        self.comment(text)
        self.log.line(f"Pull request: {url}")
        return Result("pull_request", 0, url=url, run_id=outcome.result.run_id, cost_usd=outcome.result.usage.cost_usd,
                      summary=f"{text}\n\n---\n\n{body}")

    def _why_stopped(self, outcome: Outcome) -> str:
        r, cap = outcome.result, self.inputs.max_usd
        if outcome.setup_error:
            return ("the repository's dependencies did not install in the sandbox, so the agent never started "
                    "(set `install-command` or `python-version` in the workflow if the ones it found are wrong)")
        if r.status == "out_of_budget":
            if "cost limit" in r.reason:
                return f"it reached the cost cap of ${cap:.2f} before it had a verified fix"
            if "time limit" in r.reason:
                return f"it reached the time limit of {self.inputs.max_minutes:g} minutes before it had a verified fix"
            return f"it reached a limit before it had a verified fix ({r.reason})"
        if r.status == "gave_up":
            could = None
            if self.store is not None:
                for step in self.store.steps(r.run_id):
                    if step["kind"] == "control" and step["name"] == "give_up":
                        could = json.loads(step["arguments"] or "{}").get("could_reproduce")
            if could is False:
                return "it could not reproduce the issue with a failing test"
            return "it gave up without a fix it could verify"
        if r.status == "failed":
            stage = (outcome.checks[-1].get("stage") if outcome.checks else "") or ""
            return {
                "reproduce": "its test did not reproduce the issue, so the fix could not be checked",
                "fix": "the tests did not pass with its fix",
                "suite": "the tests did not pass with its fix: it broke other tests",
                "rules": "its change broke the runner's rules (CI, lock files, test configuration, or weakened tests)",
                "imports": "its change did not import cleanly",
                "checks": "its change failed one of the repository's own checks",
                "apply": "its change did not apply to a clean checkout",
                "diff": "it made no change",
            }.get(stage, "it did not pass the runner's check" if outcome.checks else
                  "the model stopped without submitting a fix")
        if r.status == "refused":
            return "the model declined the request"
        if r.status == "stopped":
            return "it was stopped on the maintainer's machine (Ctrl-C) before it finished"
        if r.status == "blocked":
            return ("the engine tried to act outside issue-to-pr's sandboxed tools, so the run was stopped and nothing "
                    "it did is used")
        return f"it ended as `{r.status}`"

    def _report_failure(self, outcome: Outcome, facts: dict[str, str]) -> Result:
        why = self._why_stopped(outcome)
        extra = [self._tests_line(outcome, facts).replace("**", ""), self._cost_line(outcome).replace("**", "")]
        if self.ctx.run_url:
            extra.append(self._workflow_line())
        text = failure_comment(outcome=outcome, model=self._spec, label=self.label if self.labelled else None,
                               headline=f"issue-to-pr stopped without a pull request: {why}.",
                               extra=[line for x in extra for line in (x, "")][:-1])
        text += "\n\n" + marker(self._entry(outcome.result.usage.cost_usd))
        self.comment(text)
        self.log.line(f"No pull request: {why}")
        exit_code = 1 if outcome.setup_error else 0
        return Result("commented", exit_code, run_id=outcome.result.run_id, cost_usd=outcome.result.usage.cost_usd,
                      reason=why, summary=text)

    # -- what is left on the runner

    def _write_artifact(self, result: Result) -> None:
        """The run's trajectory, its patch and the final text, for the workflow's artifact upload; all redacted."""
        if self.store is None or not self.run_id:
            return
        folder = self.ctx.workdir / "artifact"
        folder.mkdir(parents=True, exist_ok=True)
        run = self.store.run(self.run_id)
        if run is not None:
            text = trajectory_text(run, self.store.steps(self.run_id))
            (folder / "trajectory.jsonl").write_text(self.redact(text), encoding="utf-8")
            if result.cost_usd is None:
                result.cost_usd = run.get("cost_usd")
        if self.patch.strip():
            (folder / "change.patch").write_text(self.redact(self.patch), encoding="utf-8", newline="\n")
        if result.summary:
            (folder / "summary.md").write_text(self.redact(result.summary) + "\n", encoding="utf-8")
        if self.record:
            (folder / "verdict.json").write_text(self.redact(json.dumps(self.record, indent=1)) + "\n", encoding="utf-8")


def write_outputs(ctx: Context, result: Result, redact: Redactor) -> None:
    """The step's outputs, and the job summary that GitHub shows on the workflow run's page."""
    values = {"status": result.status, "pull-request-url": result.url if result.status == "pull_request" else "",
              "cost-usd": f"{result.cost_usd:.4f}" if result.cost_usd is not None else "", "run-id": result.run_id}
    if ctx.output_path is not None:
        with ctx.output_path.open("a", encoding="utf-8") as fh:
            for name, value in values.items():
                fh.write(f"{name}={redact(value)}\n")
    if ctx.summary_path is not None and result.status != "ignored":
        heading = f"## issue-to-pr on #{(ctx.event.get('issue') or {}).get('number', '?')}: {result.status.replace('_', ' ')}"
        text = result.summary or (result.reason and quoted(result.reason)) or ""
        with ctx.summary_path.open("a", encoding="utf-8") as fh:
            fh.write(redact(f"{heading}\n\n{text}\n"))


def main(environ: MutableMapping[str, str] | None = None, stream: TextIO | None = None) -> int:
    environ = os.environ if environ is None else environ
    secrets = take_secrets(environ)
    ctx = Context.from_env(environ)
    inputs, problems = read_inputs(environ)
    run = ActionRun(ctx, inputs, secrets, problems, stream=stream)
    result = run.run()
    write_outputs(ctx, result, run.redact)
    level = {"pull_request": "notice", "commented": "warning", "skipped": "notice",
             "not_ready": "notice", "capped": "notice"}.get(result.status, "error")
    if result.status != "ignored":
        what = {"pull_request": f"Opened {result.url}", "commented": f"No pull request: {result.reason}.",
                "skipped": f"Not started: {result.reason}.",
                "not_ready": f"Not started: {result.reason}.",
                "capped": f"Not started: {result.reason}."}.get(result.status, f"{result.status}: {result.reason}")
        run.log.annotate(level, what)
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
