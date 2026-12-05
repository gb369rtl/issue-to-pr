"""Turn a stored run into the parts of the sheet: stages, zones, revisions, limits, evidence and diff.

Plain functions over the run store's rows, so the drawing can be tested without a browser.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ..agent.runner import Budget
from ..costs import NO_API_COST as FREE
from ..issue import split_left_out
from ..review import describe as describe_review
from ..rules import is_test_file, parse_patch

STAGES = [
    ("issue", "Issue"),
    ("locate", "Locate"),
    ("reproduce", "Reproduce"),
    ("patch", "Patch"),
    ("suite", "Suite"),
    ("pr", "Pull request"),
]
COLUMNS = "ABCDEF"
NEAR_LIMIT = 0.9


@dataclass
class Event:
    seq: int
    zone: str
    stage: str
    kind: str
    name: str
    t: float
    arguments: str
    summary: str
    is_error: bool
    ms: float | None
    attempt: int


@dataclass
class StageView:
    key: str
    title: str
    column: str
    events: int = 0
    evidence: list[str] = field(default_factory=list)
    state: str = "idle"  # idle | done | failed | active


@dataclass
class Revision:
    letter: str
    started: float
    result: str
    passed: bool | None
    tool_calls: int
    cost: float | None
    review: bool = False  # verified, but it changes existing tests


@dataclass
class Limit:
    label: str
    used: float
    limit: float | None
    text: str

    @property
    def fraction(self) -> float:
        return min(1.0, self.used / self.limit) if self.limit else 0.0

    @property
    def near(self) -> bool:
        return self.limit is not None and self.fraction >= NEAR_LIMIT


@dataclass
class DiffLine:
    kind: str  # context | add | remove | hunk | file
    old: int | None
    new: int | None
    text: str


LIVE = ("queued", "running")


def _stage_of(step: dict[str, Any], state: dict[str, Any]) -> str:
    kind, name = step["kind"], step["name"]
    args = json.loads(step["arguments"]) if step["arguments"] else {}
    if kind == "setup":
        return "issue"
    if kind == "verify":
        return "suite"
    if kind == "control":
        return "pr"
    if name in ("search_code", "read_file", "list_dir", "list_tests"):
        return "locate"
    if name == "apply_patch":
        files = [f.path for f in parse_patch(args.get("patch", ""))]
        if files and all(is_test_file(f) for f in files):
            state["current"] = "reproduce"
            return "reproduce"
        state["source_patched"] = True
        state["current"] = "patch"
        return "patch"
    if name == "run_tests":
        if args.get("selection") and not state.get("source_patched"):
            return "reproduce"
        return "suite"
    if name == "diff":
        return "patch"
    return state.get("current", "locate")


def build_sheet(run: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    result = json.loads(run["result_json"]) if run.get("result_json") else {}
    started = run["created_at"]
    views = {key: StageView(key, title, COLUMNS[i]) for i, (key, title) in enumerate(STAGES)}
    setup = {s["name"]: s for s in steps if s["kind"] == "setup"}
    views["issue"].events = 0 if setup else 1
    views["issue"].evidence = [f"#{run['issue_number']}"] if run.get("issue_number") else []
    views["issue"].state = "done"
    rows: dict[str, int] = {}
    state: dict[str, Any] = {}
    events: list[Event] = []
    config: dict[str, Any] = {}
    read_files: list[str] = []

    for s in steps:
        if s["kind"] == "config":
            config = json.loads(s["arguments"] or "{}")
            continue
        if s["kind"] == "model":
            continue
        stage = _stage_of(s, state)
        view = views[stage]
        rows[stage] = rows.get(stage, 0) + 1
        zone = f"{view.column}{rows[stage]}"
        view.events += 1
        view.state = "done"
        args = json.loads(s["arguments"]) if s["arguments"] else {}
        if s["name"] == "read_file" and args.get("path") not in read_files:
            read_files.append(args.get("path"))
        events.append(
            Event(
                seq=s["seq"], zone=zone, stage=stage, kind=s["kind"], name=s["name"] or "",
                t=round(s["at"] - started, 1),
                arguments=_setup_args(s["name"], args) if s["kind"] == "setup" else _short_args(s["name"], args),
                summary=describe_result(s["name"], s.get("result"), s["summary"]),
                is_error=bool(s["is_error"]), ms=s["ms"], attempt=s["attempt"],
            )
        )

    sandbox = _sandbox_of(setup, result)
    if sandbox:
        views["issue"].evidence.append("docker sandbox" if sandbox == "docker" else "local: no isolation")
    if "baseline" in setup:
        views["issue"].evidence.append("baseline " + (setup["baseline"]["summary"] or "").split(",")[0])
    # Before the agent starts, the limits shown are the ones the run was asked for.
    shown = config or _planned(setup)
    views["locate"].evidence = [_short_path(p) for p in read_files[:6]]
    verdicts = [s for s in steps if s["kind"] == "verify"]
    last = json.loads(verdicts[-1]["result"]) if verdicts else None
    details = (last or {}).get("details") or {}
    if details.get("reproducing_test") or details.get("before"):
        repro = details.get("reproducing_test") or ""
        failed = (details.get("before") or {}).get("failed") or []
        exc = failed[0]["exception"] if failed else None
        views["reproduce"].evidence = [repro.rsplit("::", 1)[-1]] + ([f"failed with {exc}"] if exc else [])
    views["patch"].evidence = [f"{_short_path(f['path'])} +{f['added']} −{f['removed']}" for f in result.get("files", [])]
    review = list(details.get("review") or []) if last is not None and last["passed"] else []
    if last is not None:
        views["suite"].state = "done" if last["passed"] else "failed"
        views["suite"].evidence = (
            [f"{details.get('suite_passed', '?')} passed, no new failures"] if last["passed"] else [last["problem"][:120]]
        )
        if review:
            n = len(review)
            views["suite"].evidence.append(f"△ {n} existing test{'s' if n != 1 else ''} changed")
    status = run["status"]
    views["pr"].state = {"resolved": "done", "stopped": "idle", "skipped": "idle"}.get(status, "idle" if status in LIVE else "failed")
    if status not in LIVE:
        views["pr"].events = max(views["pr"].events, 1)
    if run.get("pr_url"):
        views["pr"].evidence = ["opened as a draft", "#" + run["pr_url"].rstrip("/").rsplit("/", 1)[-1]]
    elif status == "resolved":
        views["pr"].evidence = ["ready for a pull request"] + (["△ needs review first"] if review else [])
    elif status in LIVE:
        views["pr"].evidence = []
    else:
        views["pr"].evidence = ["none: " + status.replace("_", " ")]
    if status in LIVE:
        current = events[-1].stage if events else "issue"
        views[current].state = "active"

    return {
        "run": run,
        "result": result,
        "config": shown,
        "views": [views[k] for k, _ in STAGES],
        "events": events,
        "revisions": _revisions(steps, started),
        "limits": _limits(run, result, shown),
        "certificate": _certificate(details) if details.get("reproducing_test") or details.get("before") else None,
        "review": [_review_row(item) for item in review],
        "diff": parse_diff(result.get("diff", "")),
        "sandbox": sandbox,
        "issue_text": setup["issue"]["result"] if "issue" in setup else None,
        "left_out": split_left_out(json.loads(setup["issue"]["arguments"] or "{}").get("comments_left_out", []) if "issue" in setup else []),
        "baseline": setup["baseline"]["summary"] if "baseline" in setup else None,
        "setup_log": result.get("log_tail") or (setup["image"]["result"] if "image" in setup and setup["image"]["is_error"] else None),
        "phase": phase(run, steps, config, sandbox),
        "verdict": verdict_line(run, last, details, sandbox),
        "live": status in LIVE,
        "stand_in": run.get("provider") == "scripted",
        "local_model": run.get("provider") == "local",
        "free": FREE,
    }


def _planned(setup: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if "request" not in setup:
        return {}
    req = json.loads(setup["request"]["arguments"] or "{}")
    return {
        "max_attempts": req.get("attempts"),
        "max_usd": req.get("max_usd"),
        "max_seconds": req["max_minutes"] * 60 if req.get("max_minutes") else None,
        "max_steps_per_attempt": Budget().max_steps_per_attempt,
        "effort": req.get("effort"),
    }


def _sandbox_of(setup: dict[str, dict[str, Any]], result: dict[str, Any]) -> str | None:
    for name in ("issue", "request"):
        if name in setup:
            args = json.loads(setup[name]["arguments"] or "{}")
            if args.get("sandbox"):
                return args["sandbox"]
    return result.get("sandbox")


def _setup_args(name: str | None, args: dict[str, Any]) -> str:
    if name == "issue":
        return f"{args.get('sandbox', '')} sandbox · {args.get('repository', '')}".strip(" ·")
    if name == "image" and args.get("image"):
        return str(args["image"])
    return ""


def phase(run: dict[str, Any], steps: list[dict[str, Any]], config: dict[str, Any], sandbox: str | None) -> str:
    """What a run that has not finished is doing now, in one sentence."""
    status = run["status"]
    if status == "queued":
        return "Waiting for the run ahead of it to finish."
    if status != "running":
        return ""
    done = {s["name"] for s in steps if s["kind"] == "setup"}
    if config:
        work = [s for s in steps if s["kind"] not in ("setup", "config")]
        attempt = work[-1]["attempt"] if work else 1
        calls = sum(1 for s in steps if s["kind"] == "tool")
        limit = config.get("max_attempts")
        return f"Attempt {attempt}{f' of {limit}' if limit else ''}: {calls} tool call{'s' if calls != 1 else ''} so far."
    if "baseline" in done:
        return "Starting the MCP servers in the sandbox."
    if "image" in done:
        return "Running the test suite once, before the agent starts, to record what already fails."
    if "issue" in done:
        if sandbox == "local":
            return "Copying the repository into a scratch directory."
        return ("Building the sandbox image, or reusing one built earlier. "
                "A first build downloads a few hundred megabytes and can take several minutes.")
    if "request" in done:
        return "Preparing the repository."
    return "Starting."


def verdict_line(run: dict[str, Any], last: dict[str, Any] | None, details: dict[str, Any], sandbox: str | None) -> dict[str, str]:
    """The run's outcome as a state (pass, fail, neutral) and a sentence a maintainer can act on."""
    status, reason = run["status"], (run.get("reason") or "").strip()
    where = "a fresh copy on this machine" if sandbox == "local" else "a fresh container"
    if status in LIVE:
        return {"state": "live", "title": "Running" if status == "running" else "Queued", "text": ""}
    if status == "resolved":
        if (details.get("reproducing_test") or details.get("before")) and details.get("review"):
            return {"state": "review", "title": "Needs review",
                    "text": f"The runner replayed the patch in {where}: the new test failed before the change and "
                            f"passes after it, and the suite has no new failures. {describe_review(details['review'])} "
                            "A person must check those changes before this is merged."}
        if details.get("reproducing_test") or details.get("before"):
            return {"state": "pass", "title": "Verified",
                    "text": f"The runner replayed the patch in {where}: the new test failed before the change and "
                            "passes after it, and the suite has no new failures."}
        return {"state": "pass", "title": "Passed an inside check",
                "text": "Checked inside the agent's own workspace (the command line's local mode), "
                        "so this is not an independent verdict and would not become a pull request."}
    if status == "skipped":
        why = reason.removeprefix("not started: ")
        return {"state": "neutral", "title": "Not started",
                "text": f"The runner did not start, because {why}. It said so on the issue and removed the label, "
                        "so no second pull request competes with work already under way."}
    if status == "stopped":
        return {"state": "neutral", "title": "Stopped", "text": (reason[:1].upper() + reason[1:] + ". " if reason else "") + "Nothing was verified."}
    if status == "setup_failed":
        return {"state": "fail", "title": "Setup failed",
                "text": "The repository's dependencies failed to install, so the agent never started. The install log is below."}
    if status == "gave_up":
        return {"state": "fail", "title": "The agent gave up", "text": "Its reason, in the model's own words: " + (reason or "none given")}
    if status == "out_of_budget":
        return {"state": "fail", "title": "Stopped at a limit", "text": (reason[:1].upper() + reason[1:] + ".") if reason else ""}
    if status == "refused":
        return {"state": "fail", "title": "The model declined", "text": "The model refused the request, so nothing was changed."}
    if status == "failed" and last is not None and not last.get("passed"):
        return {"state": "fail", "title": "Not verified", "text": last.get("problem") or reason}
    if status == "failed":
        return {"state": "fail", "title": "Not verified", "text": reason[:1].upper() + reason[1:] + "." if reason else ""}
    return {"state": "fail", "title": "Error", "text": reason or "The run ended on an error."}


def _short_path(path: str | None) -> str:
    """The last two parts of a path: enough to recognise it in a narrow view."""
    parts = (path or "").split("/")
    return "/".join(parts[-2:])


def describe_result(name: str | None, result: str | None, fallback: str | None) -> str:
    """One readable line for a tool result instead of its raw JSON."""
    try:
        data = json.loads(result) if result else None
    except (json.JSONDecodeError, TypeError):
        data = None
    if not isinstance(data, dict):
        return (fallback or result or "")[:160]
    if name == "search_code":
        hits = data.get("hits", [])
        where = ", ".join(sorted({f"{_short_path(h['path'])}:{h['line']}" for h in hits[:3]}))
        return f"{len(hits)} hit{'s' if len(hits) != 1 else ''}" + (f" · {where}" if where else "") + (" · more" if data.get("truncated") else "")
    if name == "read_file":
        return f"lines {data.get('start_line')}–{data.get('end_line')} of {data.get('total_lines')}"
    if name == "apply_patch":
        files = ", ".join(_short_path(f) for f in data.get("files", []))
        return f"applied · {files}" if data.get("applied") else f"refused: {(data.get('error') or '')[:120]}"
    if name == "run_tests":
        failed = data.get("failed", [])
        text = f"{len(data.get('passed', []))} passed"
        if failed:
            kinds = sorted({f.get('exception') or f.get('outcome') for f in failed})
            text += f", {len(failed)} failed: {', '.join(k for k in kinds if k)}"
        if data.get("collection_errors"):
            text += f", {len(data['collection_errors'])} collection error(s)"
        return text
    if name == "run":
        return f"exit {data.get('exit_code')}" + (" · timed out" if data.get("timed_out") else "") + f" · {(data.get('stdout') or data.get('stderr') or '').strip()[:100]}"
    if name == "diff":
        return f"{len(data.get('files', []))} file(s), {data.get('changed_lines', 0)} changed lines"
    if name == "submit":
        return "verified" if data.get("passed") else (data.get("problem") or "")[:140]
    return (fallback or "")[:160]


def _short_args(name: str | None, args: dict[str, Any]) -> str:
    if name == "apply_patch":
        files = [f.path for f in parse_patch(args.get("patch", ""))]
        return "patch " + ", ".join(files)
    if name == "submit":
        return args.get("reproducing_test", "")
    text = json.dumps(args, ensure_ascii=False)
    return text if len(text) <= 120 else text[:117] + "..."


def _revisions(steps: list[dict[str, Any]], started: float) -> list[Revision]:
    attempts = sorted({s["attempt"] for s in steps if s["kind"] not in ("config", "setup")})
    out = []
    for a in attempts:
        mine = [s for s in steps if s["attempt"] == a]
        verify = [s for s in mine if s["kind"] == "verify"]
        control = [s for s in mine if s["kind"] == "control"]
        review = False
        if verify:
            v = json.loads(verify[-1]["result"])
            result, passed = ("verified" if v["passed"] else v["problem"][:90]), v["passed"]
            review = bool(v["passed"] and (v.get("details") or {}).get("review"))
        elif control:
            result, passed = "gave up", False
        else:
            result, passed = "no submission", None
        costs = [s["cost_usd"] for s in mine if s["kind"] == "model"]
        out.append(
            Revision(
                letter=COLUMNS[a - 1] if a <= len(COLUMNS) else str(a),
                started=round(min(s["at"] for s in mine) - started, 1),
                result=result,
                passed=passed,
                tool_calls=sum(1 for s in mine if s["kind"] == "tool"),
                cost=None if any(c is None for c in costs) else round(sum(costs), 4),
                review=review,
            )
        )
    return out


def _limits(run: dict[str, Any], result: dict[str, Any], config: dict[str, Any]) -> list[Limit]:
    attempts = run.get("attempts") or 0
    cost = run.get("cost_usd")
    max_attempts = config.get("max_attempts")
    per_attempt = config.get("max_steps_per_attempt")
    max_usd = config.get("max_usd")
    max_s = config.get("max_seconds")
    duration = run.get("duration_s") or 0.0
    calls = run.get("tool_calls") or 0
    cost_limit = (Limit("Cost", 0.0, None, FREE) if run.get("provider") == "local" else
                  Limit("Cost", cost or 0.0, max_usd,
                        (f"${cost:.2f}" if cost is not None else "not known") + (f" / ${max_usd:.2f}" if max_usd else "")))
    return [
        Limit("Attempts", attempts, max_attempts, f"{attempts} / {max_attempts}" if max_attempts else str(attempts)),
        Limit("Tool calls", calls, (per_attempt * max_attempts) if per_attempt and max_attempts else None,
              f"{calls} / {per_attempt} per attempt" if per_attempt else str(calls)),
        Limit("Time", duration / 60, (max_s / 60) if max_s else None, f"{duration / 60:.1f} / {max_s / 60:.0f} min" if max_s else f"{duration / 60:.1f} min"),
        cost_limit,
    ]


def _review_row(item: dict[str, Any]) -> dict[str, Any]:
    """One changed test for the sheet: its name, what happened to its original version, and its changed lines."""
    lines = []
    for text in item.get("lines") or []:
        kind = {"-": "remove", "+": "add"}.get(text[:1], "context")
        lines.append({"kind": kind, "sign": "−" if kind == "remove" else ("+" if kind == "add" else ""),
                      "text": text[1:] if kind != "context" else text})
    if item.get("kind") == "file":
        original = "does not collect"
    else:
        original = "fails" if item.get("original_fails") else "passes"
    return {
        "test": item.get("test", ""),
        "kind": item.get("kind", "test"),
        "edited": bool(item.get("edited")),
        "original": original,
        "failure": item.get("failure") or "",
        "cases": len(item.get("failing_cases") or []),
        "lines": lines,
    }


def _certificate(details: dict[str, Any]) -> dict[str, Any]:
    before = (details.get("before") or {}).get("failed") or []
    return {
        "test": details.get("reproducing_test", ""),
        "before": f"✕ {before[0]['exception']}" if before and before[0].get("exception") else ("✕ failed" if before else "—"),
        "after": "✓ passed" if details.get("reproducing_test") in ((details.get("after") or {}).get("passed") or []) else "—",
        "suite_passed": details.get("suite_passed"),
        "new_failures": details.get("new_failures") or [],
        "baseline_failing": details.get("baseline_failing") or [],
        "flaky": details.get("flaky") or [],
        "checks": details.get("checks") or [],
        "imports": _imports_row(details.get("imports")),
    }


def _imports_row(imports: dict[str, Any] | None) -> dict[str, Any] | None:
    """The certificate's line for the import check: how many changed files compile and import, or what went wrong."""
    if not imports:
        return None
    if imports.get("error"):
        return {"state": "none", "text": "could not run: " + imports["error"]}
    if imports.get("problems"):
        return {"state": "fail", "text": "✕ " + imports["problems"][0] + (f" (+{len(imports['problems']) - 1} more)" if len(imports["problems"]) > 1 else "")}
    n = len(imports.get("files") or [])
    text = f"✓ {n} file{'s compile and import' if n != 1 else ' compiles and imports'}, no unknown names"
    if imports.get("left_out"):
        text += f"; {len(imports['left_out'])} did not import before either"
    return {"state": "pass", "text": text}


def parse_diff(diff: str) -> list[DiffLine]:
    lines: list[DiffLine] = []
    old = new = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git"):
            lines.append(DiffLine("file", None, None, raw.split(" b/", 1)[-1]))
        elif raw.startswith(("index ", "--- ", "+++ ", "new file", "deleted file", "similarity", "rename ")):
            continue
        elif raw.startswith("@@"):
            try:
                spans = raw.split("@@")[1].split()
                old = int(spans[0][1:].split(",")[0])
                new = int(spans[1][1:].split(",")[0])
            except (IndexError, ValueError):
                old = new = 0
            lines.append(DiffLine("hunk", None, None, raw))
        elif raw.startswith("+"):
            lines.append(DiffLine("add", None, new, raw[1:]))
            new += 1
        elif raw.startswith("-"):
            lines.append(DiffLine("remove", old, None, raw[1:]))
            old += 1
        elif raw.startswith("\\"):
            continue
        else:
            lines.append(DiffLine("context", old, new, raw[1:] if raw.startswith(" ") else raw))
            old += 1
            new += 1
    return lines


def side_by_side(lines: list[DiffLine]) -> list[tuple[DiffLine | None, DiffLine | None]]:
    """Pair removed and added runs line by line, the way delta lays out a side-by-side diff."""
    pairs: list[tuple[DiffLine | None, DiffLine | None]] = []
    removed: list[DiffLine] = []
    added: list[DiffLine] = []

    def flush() -> None:
        for i in range(max(len(removed), len(added))):
            pairs.append((removed[i] if i < len(removed) else None, added[i] if i < len(added) else None))
        removed.clear()
        added.clear()

    for line in lines:
        if line.kind == "remove":
            removed.append(line)
        elif line.kind == "add":
            added.append(line)
        else:
            flush()
            pairs.append((line, line))
    flush()
    return pairs


@dataclass
class RegisterRow:
    run: dict[str, Any]
    model: str
    stand_in: bool
    verdict: str
    verdict_state: str  # pass | review | fail | none
    duration: str
    cost: str
    verdict_detail: str = ""


# The runner's reasons for refusing a submission, as a few words for the register.
SHORT_PROBLEMS = [
    ("already passes", "test already passes"),
    ("was not found", "test not found"),
    ("could not be collected", "test not collected"),
    ("never reaches the bug", "not a reproduction"),
    ("not in the test body", "not a reproduction"),
    ("is skipped", "test skipped"),
    ("No test was added", "no reproducing test"),
    ("Only tests changed", "no source change"),
    ("No change was made", "no change"),
    ("do not apply", "patch does not apply"),
    ("breaks the runner's rules", "breaks a diff rule"),
    ("flaky", "flaky test"),
    ("still fails after the fix", "test still fails"),
    ("breaks other tests", "new test failures"),
    ("The repository's check", "a repository check fails"),
    ("Changed code must import", "unknown name or import error"),
    ("does not pass", "test does not pass"),
]


def short_problem(problem: str) -> str:
    for needle, label in SHORT_PROBLEMS:
        if needle in problem:
            return label
    return problem if len(problem) <= 40 else problem[:37].rstrip() + "..."


def duration_text(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {secs:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"


def register_rows(runs: list[dict[str, Any]], verdicts: dict[str, dict[str, Any]], now: float) -> list[RegisterRow]:
    """The register's columns for each run: model, the runner's verdict, wall time and cost."""
    rows = []
    for run in runs:
        status = run["status"]
        v = verdicts.get(run["id"])
        if status in LIVE:
            verdict, state = "—", "none"
        elif v is not None and v.get("passed"):
            details = v.get("details") or {}
            independent = bool(details.get("reproducing_test") or details.get("before"))
            if independent and details.get("review"):
                verdict, state = "△ needs review", "review"
            else:
                verdict, state = ("✓ verified", "pass") if independent else ("inside check only", "none")
        elif v is not None:
            problem = (v.get("problem") or "rejected").strip()
            verdict, state = "✕ " + short_problem(problem), "fail"
        elif status in ("failed", "gave_up", "out_of_budget", "refused"):
            verdict, state = "not submitted", "none"
        elif status == "skipped":
            verdict, state = "not started", "none"
        else:
            verdict, state = "—", "none"
        end = run.get("finished_at") or (now if status in LIVE else None)
        duration = duration_text(end - run["created_at"]) if end else "—"
        if status in LIVE:
            duration += " so far"
        cost = run.get("cost_usd")
        stand_in = run.get("provider") == "scripted"
        if state == "review":
            detail = describe_review((v.get("details") or {}).get("review") or [])
        else:
            detail = (v.get("problem") or "") if v is not None and not v.get("passed") else ""
        rows.append(
            RegisterRow(
                run=run,
                model="stand-in" if stand_in else (run.get("model") or "—"),
                stand_in=stand_in,
                verdict=verdict,
                verdict_state=state,
                duration=duration,
                cost=(FREE if run.get("provider") == "local" else "—" if status in LIVE and not cost
                      else f"${cost:.2f}" if cost is not None else "not known"),
                verdict_detail=detail,
            )
        )
    return rows
