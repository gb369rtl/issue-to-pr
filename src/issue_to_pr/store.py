"""The run store: one row per run and one per step, kept in SQLite.

Every step keeps its full arguments and result, not only a summary, so a run
can be read back later in the viewer or exported as a trajectory.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists runs (
    id              text primary key,
    repository      text not null,
    issue_number    integer,
    issue_title     text,
    base_commit     text,
    provider        text,
    model           text,
    status          text not null,
    attempts        integer default 0,
    tool_calls      integer default 0,
    input_tokens    integer default 0,
    output_tokens   integer default 0,
    cache_read      integer default 0,
    cache_write     integer default 0,
    cost_usd        real,
    duration_s      real,
    pr_url          text,
    reason          text,
    result_json     text,
    created_at      real not null,
    finished_at     real
);
create table if not exists steps (
    run_id          text not null references runs(id),
    seq             integer not null,
    attempt         integer not null,
    kind            text not null,
    name            text,
    arguments       text,
    result          text,
    summary         text,
    is_error        integer default 0,
    ms              real,
    input_tokens    integer,
    output_tokens   integer,
    cost_usd        real,
    at              real not null,
    primary key (run_id, seq)
);
"""


@dataclass
class RunStore:
    path: Path

    def __post_init__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def start_run(
        self,
        *,
        repository: str,
        issue_number: int,
        issue_title: str,
        base_commit: str,
        provider: str,
        model: str,
        status: str = "running",
    ) -> str:
        """Create a run. The viewer creates its runs as "queued" so they can be shown before they start."""
        run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        with closing(self._connect()) as db, db:
            db.execute(
                "insert into runs (id, repository, issue_number, issue_title, base_commit, provider, model, status, created_at)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, repository, issue_number, issue_title, base_commit, provider, model, status, time.time()),
            )
        return run_id

    def update_run(self, run_id: str, **fields: Any) -> None:
        """Change fields of a run that has not finished (finish_run also records the end time)."""
        if not fields:
            return
        names = ", ".join(f"{k} = ?" for k in fields)
        with closing(self._connect()) as db, db:
            db.execute(f"update runs set {names} where id = ?", (*fields.values(), run_id))

    def merge_result(self, run_id: str, extra: dict[str, Any]) -> None:
        """Add keys to a run's stored result without replacing what is there."""
        run = self.run(run_id)
        if run is None:
            raise KeyError(run_id)
        data = json.loads(run["result_json"]) if run.get("result_json") else {}
        data.update(extra)
        self.update_run(run_id, result_json=json.dumps(data))

    def last_seq(self, run_id: str) -> int:
        """The highest step number stored for a run, 0 if it has none."""
        with closing(self._connect()) as db:
            row = db.execute("select coalesce(max(seq), 0) from steps where run_id = ?", (run_id,)).fetchone()
        return int(row[0])

    def add_step(
        self,
        run_id: str,
        seq: int,
        attempt: int,
        kind: str,
        name: str | None,
        *,
        arguments: Any = None,
        result: str | None = None,
        summary: str | None = None,
        is_error: bool = False,
        ms: float | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cost_usd: float | None = None,
    ) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "insert into steps values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    seq,
                    attempt,
                    kind,
                    name,
                    json.dumps(arguments) if arguments is not None else None,
                    result,
                    summary,
                    int(is_error),
                    ms,
                    input_tokens,
                    output_tokens,
                    cost_usd,
                    time.time(),
                ),
            )

    def finish_run(self, run_id: str, **fields: Any) -> None:
        fields["finished_at"] = time.time()
        if "result_json" in fields and not isinstance(fields["result_json"], str):
            fields["result_json"] = json.dumps(fields["result_json"])
        names = ", ".join(f"{k} = ?" for k in fields)
        with closing(self._connect()) as db, db:
            db.execute(f"update runs set {names} where id = ?", (*fields.values(), run_id))

    def run(self, run_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute("select * from runs where id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def runs(self, limit: int = 200) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("select * from runs order by created_at desc limit ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def last_verdicts(self) -> dict[str, dict[str, Any]]:
        """For every run that submitted, the runner's last verdict on it: {"passed", "problem", "details"}."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "select s.run_id, s.result from steps s join ("
                "  select run_id, max(seq) as seq from steps where kind = 'verify' group by run_id"
                ") last on s.run_id = last.run_id and s.seq = last.seq"
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                out[row["run_id"]] = json.loads(row["result"] or "{}")
            except json.JSONDecodeError:
                continue
        return out

    def run_ids_with_step(self, kind: str, name: str) -> set[str]:
        with closing(self._connect()) as db:
            rows = db.execute("select distinct run_id from steps where kind = ? and name = ?", (kind, name)).fetchall()
        return {r[0] for r in rows}

    def runs_with_status(self, *statuses: str) -> list[dict[str, Any]]:
        marks = ", ".join("?" for _ in statuses)
        with closing(self._connect()) as db:
            rows = db.execute(f"select * from runs where status in ({marks}) order by created_at", statuses).fetchall()
        return [dict(r) for r in rows]

    def steps(self, run_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("select * from steps where run_id = ? order by seq", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def export_trajectory(self, run_id: str, out: Path) -> Path:
        """Write the run and its steps as JSON Lines: one header line, then one line per step."""
        run = self.run(run_id)
        if run is None:
            raise KeyError(run_id)
        out.write_text(trajectory_text(run, self.steps(run_id)), encoding="utf-8", newline="\n")
        return out


def trajectory_text(run: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    """A run and its steps as JSON Lines: one header line, then one line per step."""
    lines = [json.dumps({"type": "run", **run})] + [json.dumps({"type": "step", **step}) for step in steps]
    return "\n".join(lines) + "\n"
