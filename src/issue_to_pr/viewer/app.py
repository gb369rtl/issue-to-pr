"""The run viewer: a register of runs, and each run as a change sheet.

    issue-to-pr view --db runs/runs.sqlite3 --port 8080
"""

from __future__ import annotations

import tempfile
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..store import RunStore
from .sheet import build_sheet, side_by_side

HERE = Path(__file__).resolve().parent


def create_viewer(db: Path) -> FastAPI:
    store = RunStore(db)
    app = FastAPI(title="issue-to-pr runs", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")

    def load(run_id: str) -> tuple[dict, list[dict]]:
        run = store.run(run_id)
        if run is None:
            raise HTTPException(404, f"no run {run_id}")
        return run, store.steps(run_id)

    @app.get("/", response_class=HTMLResponse)
    def register(request: Request):
        return templates.TemplateResponse(request, "register.html", {"runs": store.runs()})

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def sheet(request: Request, run_id: str):
        run, steps = load(run_id)
        ctx = build_sheet(run, steps)
        ctx["split"] = side_by_side(ctx["diff"])
        return templates.TemplateResponse(request, "run.html", ctx)

    @app.get("/runs/{run_id}/events")
    def events(run_id: str, after: int = 0):
        run, steps = load(run_id)
        ctx = build_sheet(run, steps)
        return JSONResponse({"status": run["status"], "events": [asdict(e) for e in ctx["events"] if e.seq > after]})

    @app.get("/runs/{run_id}/trajectory.jsonl")
    def trajectory(run_id: str):
        load(run_id)
        out = Path(tempfile.mkdtemp(prefix="itp-traj-")) / f"{run_id}.jsonl"
        store.export_trajectory(run_id, out)
        return FileResponse(out, media_type="application/x-ndjson", filename=out.name)

    return app
