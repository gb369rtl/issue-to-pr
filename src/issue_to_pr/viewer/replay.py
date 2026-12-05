"""Replay pages: recorded runs drawn as a static site, by the web app's own templates.

    issue-to-pr replay add-run --db runs/runs.sqlite3 --run 20261127-174822-3ff714
    issue-to-pr replay add-grade --report <harness logs>/<task>/report.json [--report ...]
    issue-to-pr replay build --out _site

Everything the site is built from is committed under `replay/data/`, and small:

- `replays.json`, written by hand: which runs to show and in what order, where each
  benchmark issue came from (the public issue, the maintainers' own fix, the
  repository's licence), and which run the New run form shows the settings of;
- `runs/<run id>.json`: a run and its steps, exactly as the run store holds them;
- `hidden-tests.json`: SWE-rebench's grade of each benchmark patch, from the
  harness's own reports.

The pages are the app's pages, drawn by the same functions from the same rows, with
every link made relative so the site works under any path (GitHub Pages serves it
under /issue-to-pr/). Nothing here calls a model or needs a server; what would need
one, the New run form, is shown in its recorded state and disabled.

The site's front door (index.html) is live, not a recording: the install page, where a
short form writes the workflow file that runs issue-to-pr as a GitHub Action in the
visitor's own repository (github/workflow.py, filled in the browser by static/install.js).
It carries a live band and never the replay band; every other page carries the replay
band. The replay's own landing page is replay/index.html. Every page sets a
Content-Security-Policy: the live page allows its one same-origin script and nothing
inline; the replay pages allow no script at all.
"""

from __future__ import annotations

import datetime as dt
import json
import posixpath
import re
import shutil
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from .. import __version__
from ..bench.stats import wilson
from ..github import workflow as wf
from ..store import RunStore, trajectory_text
from .app import HERE, sheet_context
from .service import DEFAULT_MODEL, EFFORTS, Catalog, ModelOption, model_options
from .sheet import duration_text, register_rows

DATA_DIR = Path("replay") / "data"
# Every page says this in the band at its top; the link check looks for it.
NOT_LIVE = "replayed: not live"
# The live page says this in its band instead, and never carries the replay band.
LIVE_BAND = ("The form writes the workflow that runs the real product in your repository, on your own key. "
             "Nothing on this page is a recording.")
LIVE_PAGES = ("index.html",)
# Every page of the site carries this, so a rebuild knows the folder is an earlier build of it.
SITE_MARK = '<meta name="generator" content="issue-to-pr site">'
# GitHub Pages cannot send headers, so the policy is a <meta> on each page.
LIVE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
            "connect-src 'none'; form-action 'none'; base-uri 'none'")
# The run pages draw the limits' dimension lines with inline widths; no page of the replay runs a script.
REPLAY_CSP = "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self'; font-src 'self'; form-action 'none'; base-uri 'none'"
MODEL_NAMES = {"anthropic:claude-opus-5-5": "Claude Opus 5.5", "anthropic:claude-haiku-5-5": "Claude Haiku 5.5"}
STATIC = ("theme.css", "install.js", "fonts/martian-mono-latin.woff2", "fonts/red-hat-text-latin.woff2",
          "fonts/OFL-MartianMono.txt", "fonts/OFL-RedHatText.txt")
_RUN_PATH = re.compile(r"^/runs/(\d{8}-\d{6}-[0-9a-f]{6})(/change\.patch|/trajectory\.jsonl)?$")


class ReplayError(Exception):
    """The data is incomplete, or the built site has a broken link."""


# ---------------------------------------------------------------- recording the data


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def add_run(store: RunStore, run_id: str, data_dir: Path = DATA_DIR) -> Path:
    """Copy one run and its steps out of a run store into `runs/<run id>.json`, one step per line."""
    run = store.run(run_id)
    if run is None:
        raise ReplayError(f"There is no run {run_id} in {store.path}.")
    steps = store.steps(run_id)
    lines = ['{"run":' + _compact(run) + ',"steps":[']
    lines += [_compact(s) + ("," if i < len(steps) - 1 else "") for i, s in enumerate(steps)]
    lines.append("]}")
    path = data_dir / "runs" / f"{run_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def compact_report(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The SWE-rebench harness's report for its tasks, reduced to counts and the names of failing tests."""
    def part(status: dict[str, Any], key: str) -> dict[str, Any]:
        tests = status.get(key) or {}
        return {"passed": len(tests.get("success") or []), "failed": list(tests.get("failure") or [])}

    out: dict[str, dict[str, Any]] = {}
    for task, entry in report.items():
        status = entry.get("tests_status") or {}
        out[task] = {
            "resolved": bool(entry.get("resolved")),
            "patch_applied": bool(entry.get("patch_successfully_applied")),
            "fail_to_pass": part(status, "FAIL_TO_PASS"),
            "pass_to_pass": part(status, "PASS_TO_PASS"),
        }
    return out


def add_grade(reports: list[Path], data_dir: Path = DATA_DIR) -> Path:
    """Merge the harness's per-task `report.json` files into `hidden-tests.json`."""
    path = data_dir / "hidden-tests.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for report in reports:
        data.update(compact_report(json.loads(report.read_text(encoding="utf-8"))))
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{_compact(task)}:{_compact(data[task])}" for task in sorted(data)]
    path.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- reading it back


@dataclass(frozen=True)
class Replay:
    entry: dict[str, Any]  # its line in replays.json
    run: dict[str, Any]
    steps: list[dict[str, Any]]
    grade: dict[str, Any] | None  # SWE-rebench's hidden tests, for a benchmark task

    @property
    def id(self) -> str:
        return self.run["id"]

    @property
    def config(self) -> dict[str, Any]:
        return next((json.loads(s["arguments"] or "{}") for s in self.steps if s["kind"] == "config"), {})

    @property
    def stand_in(self) -> bool:
        return self.run.get("provider") == "scripted"

    @property
    def model(self) -> str:
        if self.stand_in:
            return "stand-in model"
        spec = self.config.get("model") or f"{self.run.get('provider')}:{self.run.get('model')}"
        return MODEL_NAMES.get(spec, spec)

    @property
    def recorded(self) -> str:
        day = dt.datetime.fromtimestamp(self.run["created_at"], dt.UTC)
        return f"{day.day} {day:%B %Y}"

    @property
    def wall(self) -> float:
        return self.run["finished_at"] - self.run["created_at"]

    def last_verdict(self) -> dict[str, Any] | None:
        verdicts = [s for s in self.steps if s["kind"] == "verify"]
        return json.loads(verdicts[-1]["result"] or "{}") if verdicts else None


def load(data_dir: Path = DATA_DIR) -> tuple[dict[str, Any], list[Replay]]:
    """replays.json and the runs it names, in its order. Real-model runs must come before stand-in ones."""
    manifest = json.loads((data_dir / "replays.json").read_text(encoding="utf-8"))
    grades_file = data_dir / "hidden-tests.json"
    grades = json.loads(grades_file.read_text(encoding="utf-8")) if grades_file.exists() else {}
    replays = []
    for entry in manifest["runs"]:
        path = data_dir / "runs" / f"{entry['run']}.json"
        if not path.exists():
            raise ReplayError(f"{path} is missing: copy the run in with `issue-to-pr replay add-run`.")
        record = json.loads(path.read_text(encoding="utf-8"))
        grade = None
        if entry.get("task"):
            grade = grades.get(entry["task"])
            if grade is None:
                raise ReplayError(f"No hidden-test grade for {entry['task']}: add it with `issue-to-pr replay add-grade`.")
        replays.append(Replay(entry, record["run"], record["steps"], grade))
    seen_stand_in = False
    for r in replays:
        if seen_stand_in and not r.stand_in:
            raise ReplayError("replays.json lists a stand-in run before a real-model one; real recordings come first.")
        seen_stand_in = seen_stand_in or r.stand_in
    return manifest, replays


# ---------------------------------------------------------------- what the pages say


def source_view(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Where a benchmark issue came from: the public issue, its repository and the maintainers' own fix."""
    if not entry.get("task"):
        return None
    repo = entry["repository"]
    base = f"https://github.com/{repo}"
    return {
        "task": entry["task"],
        "repository": repo,
        "owner": repo.split("/", 1)[0],
        "name": repo.split("/", 1)[-1],
        "repo_url": base,
        "issue": entry["issue"],
        "issue_url": f"{base}/issues/{entry['issue']}",
        "fix_pr": entry["fix_pr"],
        "fix_url": f"{base}/pull/{entry['fix_pr']}",
        "licence": entry["licence"],
    }


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def grade_view(grade: dict[str, Any] | None) -> dict[str, Any]:
    """SWE-rebench's hidden tests, as a stamp beside the runner's verdict and as a register cell."""
    if grade is None:
        return {"state": "neutral", "title": "No hidden tests", "short": "none", "detail": "not a benchmark task",
                "by": "Hidden tests", "failed": [], "broke": [],
                "text": "This is the bundled demo, not a benchmark task, so the runner's own check is the only one."}
    f2p, p2p = grade["fail_to_pass"], grade["pass_to_pass"]
    n, failed = f2p["passed"] + len(f2p["failed"]), f2p["failed"]
    m, broke = p2p["passed"] + len(p2p["failed"]), p2p["failed"]
    fix = "from the maintainers' fix"
    if not failed:
        text = f"The one test {fix} passes." if n == 1 else f"All {n} tests {fix} pass."
    elif not f2p["passed"]:
        text = f"The one test {fix} fails." if n == 1 else f"All {n} tests {fix} fail."
    else:
        text = f"{f2p['passed']} of the {n} tests {fix} pass; {len(failed)} {_plural(len(failed), 'fails', 'fail')}."
    if broke:
        text += f" {len(broke)} of the {m} tests of existing behaviour now {_plural(len(broke), 'fails', 'fail')}."
    elif m:
        text += f" All {m} tests of existing behaviour still pass."
    if not grade.get("patch_applied", True):
        text = "The patch did not apply in the harness's container. " + text
    detail = f"{f2p['passed']} of {n} pass" + (f", {len(broke)} existing {_plural(len(broke), 'test', 'tests')} broke" if broke else "")
    resolved = grade["resolved"]
    return {
        "state": "pass" if resolved else "fail",
        "title": "Resolved" if resolved else "Not resolved",
        "short": "✓ resolved" if resolved else "✕ not resolved",
        "detail": detail,
        "by": "SWE-rebench's hidden tests, run afterwards; the agent never saw them",
        "text": text,
        "failed": failed,
        "broke": broke,
    }


def band(replays: list[Replay], noun: str = "") -> str:
    """The label at the top of every page: what was recorded, when, with which model, and that it is a replay."""
    dates = list(dict.fromkeys(r.recorded for r in sorted(replays, key=lambda r: r.run["created_at"])))
    models = list(dict.fromkeys(r.model for r in replays))
    noun = noun or ("Recorded run" if len(replays) == 1 else "Recorded runs")
    return f"{noun}, {' and '.join(dates)}, {' and '.join(models)}, {NOT_LIVE}."


def headline(replays: list[Replay]) -> dict[str, Any]:
    """The measured numbers the landing page leads with, computed from the recorded runs."""
    bench = [r for r in replays if r.grade is not None]
    demo = [r for r in replays if r.grade is None and not r.stand_in]
    out: dict[str, Any] = {}
    if bench:
        resolved = sum(1 for r in bench if r.grade["resolved"])
        verified = sum(1 for r in bench if (r.last_verdict() or {}).get("passed"))
        low, high = wilson(resolved, len(bench))
        cost = sum(r.run["cost_usd"] or 0.0 for r in bench)
        out["bench"] = {
            "n": len(bench), "verified": verified, "resolved": resolved,
            "interval": f"{low * 100:.0f}–{high * 100:.0f}%",
            "cost": f"${cost:.2f}", "per_issue": f"${cost / len(bench):.2f}",
            "per_resolved": f"${cost / resolved:.2f}" if resolved else "—",
            "agent_minutes": f"{statistics.median(r.run['duration_s'] for r in bench) / 60:.1f}",
            "wall_minutes": f"{statistics.median(r.wall for r in bench) / 60:.1f}",
            "effort": ", ".join(dict.fromkeys(str(r.config.get("effort", "—")) for r in bench)),
            "model": ", ".join(dict.fromkeys(r.model for r in bench)),
            "recorded": ", ".join(dict.fromkeys(r.recorded for r in bench)),
        }
    if demo:
        d = demo[0]
        out["demo"] = {
            "attempts": d.run["attempts"], "tool_calls": d.run["tool_calls"], "cost": f"${d.run['cost_usd']:.2f}",
            "agent_seconds": f"{d.run['duration_s']:.1f}", "wall": duration_text(d.wall), "model": d.model,
            "effort": d.config.get("effort", "—"), "recorded": d.recorded, "status": d.run["status"],
        }
    return out


# ---------------------------------------------------------------- links


def site_path(app_path: str) -> str:
    """Where the web app's page at `app_path` is in the static site."""
    if app_path == "/use":
        return "index.html"
    if app_path == "/replay":
        return "replay/index.html"
    if app_path == "/":
        return "runs/index.html"
    if app_path == "/runs/new":
        return "runs/new/index.html"
    if app_path.startswith("/static/"):
        return app_path.removeprefix("/")
    m = _RUN_PATH.match(app_path)
    if m:
        return f"runs/{m.group(1)}/" + (m.group(2).removeprefix("/") if m.group(2) else "index.html")
    raise ReplayError(f"The replay has no page for {app_path}.")


def linker(page: str) -> Callable[[str], str]:
    """The `link` the templates call, for one page: the app's path, relative to that page."""
    here = posixpath.dirname(page) or "."

    def link(app_path: str) -> str:
        return posixpath.relpath(site_path(app_path), here)

    return link


# ---------------------------------------------------------------- the site


@dataclass(frozen=True)
class Page:
    path: str  # relative to the site's root, with "/" separators
    template: str
    context: dict[str, Any]


def inline_code(text: str) -> Markup:
    """`like this` in a sentence as <code>like this</code>; the rest of the text stays escaped."""
    parts = escape(text).split("`")
    return Markup("".join(f"<code>{part}</code>" if i % 2 else part for i, part in enumerate(parts)))


def _environment(replays: list[Replay]) -> Environment:
    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape())
    env.filters["inline_code"] = inline_code
    env.globals.update(
        csrf="",
        version=__version__,
        stand_in_only=all(r.stand_in for r in replays),
        status_label=lambda s: (s or "").replace("_", " "),
    )
    return env


def _form_context(manifest: dict[str, Any], replays: list[Replay]) -> dict[str, Any]:
    """The New run form, filled in with the settings of the run that replays.json names."""
    form = manifest["form"]
    r = next((x for x in replays if x.id == form["run"]), None)
    if r is None:
        raise ReplayError(f"replays.json's form names run {form['run']}, which it does not list.")
    issue = next(s for s in r.steps if s["kind"] == "setup" and s["name"] == "issue")
    _, _, body = (issue["result"] or "").partition("\n\n")
    config = r.config
    catalog = Catalog.build([])
    # The models the form offered when the run was recorded: Claude Opus 5.5 (a key was set) and the stand-in.
    models = [ModelOption(DEFAULT_MODEL, MODEL_NAMES[DEFAULT_MODEL], "anthropic", DEFAULT_MODEL), *model_options({})]
    values = {
        "repo": catalog.demo.key if catalog.demo else "",
        "model": config.get("model", ""),
        "sandbox": json.loads(issue["arguments"] or "{}").get("sandbox", ""),
        "attempts": str(config.get("max_attempts", "")),
        "max_usd": f"{config.get('max_usd', 0):g}",
        "max_minutes": f"{config.get('max_seconds', 0) / 60:g}",
        "effort": config.get("effort", ""),
        "number": str(r.run.get("issue_number") or ""),
        "title": r.run.get("issue_title") or "",
        "body": body.strip(),
    }
    if values["model"] not in {m.key for m in models}:
        raise ReplayError(f"The recorded model {values['model']} is not one the form offers.")
    return {
        "catalog": catalog, "models": models, "docker": (True, form["docker"]), "docker_hint": "",
        "values": values, "errors": {}, "efforts": EFFORTS, "demo": (values["title"], values["body"]),
        "has_repos_flag": False, "form_run": r,
    }


def picks(replays: list[Replay]) -> list[dict[str, Any]]:
    """The recorded runs the front door points at: the benchmark issues the hidden tests resolved, then the demo."""
    chosen = [r for r in replays if r.grade is not None and r.grade["resolved"]][:2]
    chosen += [r for r in replays if r.grade is None and not r.stand_in][:1]
    out = []
    for r in chosen:
        cost = f"${r.run['cost_usd']:.2f}" if r.run.get("cost_usd") is not None else "cost not known"
        if r.grade is not None:
            src = source_view(r.entry) or {}
            what = (f"{src.get('repository')}#{src.get('issue')}: verified by the runner and resolved by the hidden tests, "
                    f"{r.model}, {cost}")
        else:
            what = f"the bundled demo issue, {r.model}, {cost}"
        out.append({"id": r.id, "run": r.run, "what": what})
    return out


def measured(manifest: dict[str, Any], data_dir: Path = DATA_DIR) -> list[dict[str, Any]]:
    """Runs measured outside the replay that the install page quotes (a real run of the GitHub Action on the
    demo issue), read from the trajectory committed with them, so the page cannot drift from the evidence."""
    out = []
    for entry in manifest.get("measured", []):
        path = (data_dir / entry["trajectory"]).resolve()
        if not path.is_file():
            raise ReplayError(f"{path} is missing: the measured run in replays.json needs its trajectory.")
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        run = lines[0]
        config = next((json.loads(s.get("arguments") or "{}") for s in lines[1:] if s.get("kind") == "config"), {})
        spec = config.get("model") or f"{run.get('provider')}:{run.get('model')}"
        cost = run.get("cost_usd")
        out.append({"what": entry["what"], "model": MODEL_NAMES.get(spec, spec), "effort": config.get("effort", "—"),
                    "cost": f"${cost:.4f}" if cost is not None else "not known", "status": run.get("status")})
    return out


ENGINE_CARDS = (
    {"id": "claude-cli", "title": "Claude Code, on your Claude plan",
     "what": ("The runner installs the official Claude Code CLI and runs it with `claude -p`, signed in with your own "
              "token. The run draws on your plan's usage limits, not dollars."),
     "secret_step": ("Run `claude setup-token` on your own machine and store the token as the repository secret "
                     "CLAUDE_CODE_OAUTH_TOKEN (`gh secret set CLAUDE_CODE_OAUTH_TOKEN`). It goes only to the claude "
                     "process, is never written or logged, and is tied to your own subscription: for a secret several "
                     "people share, Anthropic recommends an API key instead (anthropic-api-key works here too)."),
     "rule": ("Anthropic: an end user may sign in to \"the unmodified Claude Code binary with their own Claude "
              "subscription\"; tools \"may not collect, store, or intermediate Claude.ai credentials\"."),
     "rule_source": "Claude Code: Legal and compliance", "rule_url": "https://code.claude.com/docs/en/legal-and-compliance"},
    {"id": "codex-cli", "title": "Codex, on your OpenAI key",
     "what": ("The runner installs the official Codex CLI and runs `codex exec --json` with your OpenAI API key. "
              "A ChatGPT sign-in works in local mode only."),
     "secret_step": ("Store your OpenAI API key as the repository secret OPENAI_API_KEY (`gh secret set OPENAI_API_KEY`). "
                     "It goes only to the codex process, as CODEX_API_KEY, and is never written or logged."),
     "rule": ("OpenAI: \"The right way to authenticate automation is with an API key\", and for a ChatGPT sign-in in "
              "CI, \"Do not use this workflow for public or open-source repositories.\""),
     "rule_source": "Maintain Codex account auth in CI/CD", "rule_url": "https://learn.chatgpt.com/docs/auth/ci-cd-auth"},
)
LOCAL_COMMANDS = """\
git clone https://github.com/gb369rtl/issue-to-pr && cd issue-to-pr && uv sync
# watch a repository: each issue you label runs, one at a time; Ctrl-C stops
uv run issue-to-pr watch OWNER/REPO --engine claude-cli
uv run issue-to-pr watch OWNER/REPO --engine codex-cli --billing plan
# or one issue, now
uv run issue-to-pr run https://github.com/OWNER/REPO/issues/7 --engine claude-cli"""

PLUGIN_COMMANDS = """\
/plugin marketplace add gb369rtl/issue-to-pr
/plugin install issue-to-pr@issue-to-pr"""


def engine_cards() -> list[dict[str, Any]]:
    """The front door's "your own AI tool" blocks, each with the exact workflow file `issue-to-pr workflow --engine` prints."""
    return [{**card, "workflow": wf.render(wf.WorkflowValues(engine=card["id"]))} for card in ENGINE_CARDS]


def front_door(project: str, replays: list[Replay], runs_measured: list[dict[str, Any]] | None = None) -> Page:
    """The live install page: use it on your repository, then see a recorded run, then run it yourself."""
    defaults = {"label": wf.DEFAULT_LABEL, "model": wf.DEFAULT_MODEL, "effort": wf.DEFAULT_EFFORT,
                "max_usd": wf.DEFAULT_MAX_USD, "ref": wf.DEFAULT_REF}
    return Page("index.html", "install.html", {
        "live": {"repository": project, "quick_start": f"{project}#quick-start", "band": LIVE_BAND},
        "csp": LIVE_CSP,
        "workflow": wf.render(), "template": wf.TEMPLATE, "defaults": defaults,
        "models": wf.model_prices(), "efforts": wf.EFFORTS,
        "numbers": headline(replays), "picks": picks(replays), "measured": runs_measured or [],
        "engines": engine_cards(), "local_commands": LOCAL_COMMANDS, "plugin_commands": PLUGIN_COMMANDS,
        "links": {"prices": f"{project}/blob/main/src/issue_to_pr/llm/prices.json",
                  "engines": f"{project}#use-it-with-your-own-ai-tool",
                  "mcp": f"{project}#inside-your-own-coding-agent-mcp-server-and-claude-code-plugin",
                  "local_model": f"{project}#a-model-you-run-yourself-local-and-compat-experimental",
                  "results": f"{project}/blob/main/RESULTS.md", "action": f"{project}/blob/main/action.yml"},
    })


def pages(manifest: dict[str, Any], replays: list[Replay], data_dir: Path = DATA_DIR) -> list[Page]:
    project = manifest["project"]["repository"].rstrip("/")
    common = {"repository": project, "quick_start": f"{project}#quick-start"}
    sources = {r.id: source_view(r.entry) for r in replays}
    grades = {r.id: grade_view(r.grade) for r in replays}
    newest = sorted(replays, key=lambda r: r.run["created_at"], reverse=True)
    rows = register_rows([r.run for r in newest], {r.id: v for r in replays if (v := r.last_verdict())}, time.time())
    by_id = {row.run["id"]: row for row in rows}
    out = [
        front_door(project, replays, measured(manifest, data_dir)),
        Page("replay/index.html", "landing.html", {
            "replay": {**common, "band": band(replays)},
            "replays": replays, "sources": sources, "grades": grades, "rows": by_id,
            "numbers": headline(replays),
            "links": {"problem": f"{project}#the-problem", "results": f"{project}/blob/main/RESULTS.md",
                      "results_bench": f"{project}/blob/main/RESULTS.md#2026-11-27-the-first-real-issues-with-claude-opus-55",
                      "bench_data": f"{project}/tree/main/results/bench-2026-11-27",
                      "data": f"{project}/tree/main/replay/data", "demo_repo": f"{project}/tree/main/examples/demo-repo"},
        }),
        Page("runs/index.html", "register.html", {
            "replay": {**common, "band": band(replays)}, "runs": rows, "sources": sources, "grades": grades,
            "bench": headline(replays).get("bench"),
        }),
    ]
    form = _form_context(manifest, replays)
    out.append(Page("runs/new/index.html", "new.html", {
        **form, "replay": {**common, "band": band([form["form_run"]])},
    }))
    for r in replays:
        ctx = sheet_context(r.run, r.steps)
        ctx.update(managed=False, stopping=False, ahead=0, source=sources[r.id], grade=grades[r.id],
                   replay={**common, "band": band([r]), "kind": r.entry.get("kind", "")})
        ctx["demo_repo"] = f"{project}/tree/main/examples/demo-repo"
        out.append(Page(f"runs/{r.id}/index.html", "run.html", ctx))
    return out


def _prepare(out: Path) -> None:
    """Empty the output folder, but only if it is empty already or holds an earlier replay."""
    if out.exists():
        index = out / "index.html"
        text = index.read_text(encoding="utf-8", errors="replace") if index.is_file() else ""
        earlier = SITE_MARK in text or NOT_LIVE in text
        if any(out.iterdir()) and not earlier:
            raise ReplayError(f"{out} is not empty and is not an earlier replay, so it was left alone.")
        shutil.rmtree(out)
    out.mkdir(parents=True)


def build_site(out: Path, data_dir: Path = DATA_DIR) -> list[Path]:
    """Write the static site to `out` and check every link in it. Returns the files written."""
    manifest, replays = load(data_dir)
    _prepare(out)
    written: list[Path] = []
    for name in STATIC:
        target = out / "static" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / "static" / name, target)
        written.append(target)
    env = _environment(replays)
    for page in pages(manifest, replays, data_dir):
        target = out / page.path
        target.parent.mkdir(parents=True, exist_ok=True)
        html = env.get_template(page.template).render(link=linker(page.path), **{"csp": REPLAY_CSP, **page.context})
        target.write_text(html, encoding="utf-8")
        written.append(target)
    for r in replays:
        folder = out / "runs" / r.id
        result = json.loads(r.run["result_json"]) if r.run.get("result_json") else {}
        patch = result.get("patch") or result.get("diff") or ""
        if patch.strip():
            (folder / "change.patch").write_text(patch, encoding="utf-8", newline="\n")
            written.append(folder / "change.patch")
        (folder / "trajectory.jsonl").write_text(trajectory_text(r.run, r.steps), encoding="utf-8", newline="\n")
        written.append(folder / "trajectory.jsonl")
    problems = check_site(out)
    if problems:
        raise ReplayError("The built site has problems:\n" + "\n".join(problems))
    return written


# ---------------------------------------------------------------- the link check


class _Refs(HTMLParser):
    """The links and ids of one HTML page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if value is not None and name in ("href", "src", "action", "poster"):
                self.refs.append(value)
            elif value is not None and name == "id":
                self.ids.add(value)


def check_site(out: Path, live: tuple[str, ...] = LIVE_PAGES) -> list[str]:
    """Every local link and asset resolves, no path is absolute, the live pages carry the live band and
    every other page the replay band, every page has a Content-Security-Policy, and no page runs an
    inline or third-party script."""
    root = out.resolve()
    problems: list[str] = []
    ids: dict[Path, set[str]] = {}
    refs: dict[Path, list[str]] = {}
    for html in sorted(root.rglob("*.html")):
        text = html.read_text(encoding="utf-8")
        parser = _Refs()
        parser.feed(text)
        ids[html], refs[html] = parser.ids, parser.refs
        where = html.relative_to(root).as_posix()
        replay_band = 'class="replay-band"' in text and NOT_LIVE in text
        if where in live:
            if 'class="live-band"' not in text:
                problems.append(f"{where}: a live page without the live band")
            if 'class="replay-band"' in text or NOT_LIVE in text:
                problems.append(f"{where}: a live page carries the replay band")
        elif not replay_band:
            problems.append(f"{where}: no replay band saying '{NOT_LIVE}'")
        if 'http-equiv="Content-Security-Policy"' not in text:
            problems.append(f"{where}: no Content-Security-Policy")
        for tag in re.findall(r"<script\b[^>]*>", text, re.IGNORECASE):
            src = re.search(r'\bsrc="([^"]*)"', tag)
            if src is None:
                problems.append(f"{where}: an inline script")
            elif urlsplit(src.group(1)).scheme or src.group(1).startswith("//"):
                problems.append(f"{where}: a third-party script {src.group(1)}")
    for css in sorted(root.rglob("*.css")):
        refs[css] = re.findall(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", css.read_text(encoding="utf-8"))
    for page, values in refs.items():
        where = page.relative_to(root)
        for value in values:
            parts = urlsplit(value)
            if parts.scheme in ("http", "https", "mailto", "data"):
                continue
            if parts.scheme or parts.netloc or value.startswith(("/", "\\")):
                problems.append(f"{where}: absolute link {value}")
                continue
            target = (page.parent / unquote(parts.path)).resolve() if parts.path else page
            if target.is_dir():
                target = target / "index.html"
            if not target.is_relative_to(root):
                problems.append(f"{where}: {value} leaves the site")
            elif not target.is_file():
                problems.append(f"{where}: {value} does not exist")
            elif parts.fragment and target in ids and unquote(parts.fragment) not in ids[target]:
                problems.append(f"{where}: {value} points at an id the page does not have")
    return problems
