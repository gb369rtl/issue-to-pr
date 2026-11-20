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

    def start_run(self, *, repository: str, issue_number: int, issue_title: str, base_commit: str, provider: str, model: str) -> str:
        run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        with closing(self._connect()) as db, db:
            db.execute(
                "insert into runs (id, repository, issue_number, issue_title, base_commit, provider, model, status, created_at)"
                " values (?, ?, ?, ?, ?, ?, ?, 'running', ?)",
                (run_id, repository, issue_number, issue_title, base_commit, provider, model, time.time()),
            )
        return run_id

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

    def steps(self, run_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("select * from steps where run_id = ? order by seq", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def export_trajectory(self, run_id: str, out: Path) -> Path:
        """Write the run and its steps as JSON Lines: one header line, then one line per step."""
        run = self.run(run_id)
        if run is None:
            raise KeyError(run_id)
        with out.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"type": "run", **run}) + "\n")
            for step in self.steps(run_id):
                fh.write(json.dumps({"type": "step", **step}) + "\n")
        return out
