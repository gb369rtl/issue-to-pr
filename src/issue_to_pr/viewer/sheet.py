"""Turn a stored run into the parts of the sheet: stages, zones, revisions, limits, evidence and diff.

Plain functions over the run store's rows, so the drawing can be tested without a browser.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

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


def _stage_of(step: dict[str, Any], state: dict[str, Any]) -> str:
    kind, name = step["kind"], step["name"]
    args = json.loads(step["arguments"]) if step["arguments"] else {}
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
    views["issue"].events = 1
    views["issue"].evidence = [f"#{run['issue_number']}"]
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
                t=round(s["at"] - started, 1), arguments=_short_args(s["name"], args),
                summary=describe_result(s["name"], s.get("result"), s["summary"]),
                is_error=bool(s["is_error"]), ms=s["ms"], attempt=s["attempt"],
            )
        )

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
    if last is not None:
        views["suite"].state = "done" if last["passed"] else "failed"
        views["suite"].evidence = (
            [f"{details.get('suite_passed', '?')} passed, no new failures"] if last["passed"] else [last["problem"][:120]]
        )
    status = run["status"]
    views["pr"].state = {"resolved": "done", "running": "active"}.get(status, "failed")
    if status != "running":
        views["pr"].events = max(views["pr"].events, 1)
    if run.get("pr_url"):
        views["pr"].evidence = ["opened as a draft", "#" + run["pr_url"].rstrip("/").rsplit("/", 1)[-1]]
    elif status == "resolved":
        views["pr"].evidence = ["ready for a pull request"]
    else:
        views["pr"].evidence = ["none: " + status.replace("_", " ")]
    if status == "running":
        current = events[-1].stage if events else "locate"
        views[current].state = "active"

    return {
        "run": run,
        "result": result,
        "config": config,
        "views": [views[k] for k, _ in STAGES],
        "events": events,
        "revisions": _revisions(steps, started),
        "limits": _limits(run, result, config),
        "certificate": _certificate(details) if details else None,
        "diff": parse_diff(result.get("diff", "")),
    }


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
    attempts = sorted({s["attempt"] for s in steps if s["kind"] != "config"})
    out = []
    for a in attempts:
        mine = [s for s in steps if s["attempt"] == a]
        verify = [s for s in mine if s["kind"] == "verify"]
        control = [s for s in mine if s["kind"] == "control"]
        if verify:
            v = json.loads(verify[-1]["result"])
            result, passed = ("verified" if v["passed"] else v["problem"][:90]), v["passed"]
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
    return [
        Limit("Attempts", attempts, max_attempts, f"{attempts} / {max_attempts}"),
        Limit("Tool calls", run.get("tool_calls") or 0, (per_attempt * max_attempts) if per_attempt and max_attempts else None,
              f"{run.get('tool_calls') or 0} / {per_attempt} per attempt"),
        Limit("Time", duration / 60, (max_s / 60) if max_s else None, f"{duration / 60:.1f} / {max_s / 60:.0f} min" if max_s else f"{duration / 60:.1f} min"),
        Limit("Cost", cost or 0.0, max_usd, (f"${cost:.2f}" if cost is not None else "not known") + (f" / ${max_usd:.2f}" if max_usd else "")),
    ]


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
    }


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
