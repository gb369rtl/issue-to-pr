"""The run viewer: a register of runs, a form to start one, and each run as a change sheet.

    issue-to-pr serve --db runs/runs.sqlite3 --port 8080 [--repos PATH ...]

There is no login. The server binds to localhost by default, checks the Host
header (so a web page cannot reach it through DNS rebinding) and requires a
per-process token on every form it accepts (so another site cannot post to it).
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import __version__
from ..llm import LLM, make_llm
from ..store import RunStore
from .drafts import draft_for
from .markdown import render_markdown
from .service import (
    EFFORTS,
    Catalog,
    DockerProbe,
    Limits,
    RunManager,
    Settings,
    configuration,
    default_model_key,
    demo_issue,
    docker_hint,
    model_options,
    parse_form,
)
from .sheet import LIVE, build_sheet, register_rows, side_by_side

HERE = Path(__file__).resolve().parent
LOCAL_HOSTS = ["127.0.0.1", "localhost", "::1", "[::1]"]


def create_viewer(
    db: Path,
    *,
    repos: list[Path] | None = None,
    settings: Settings | None = None,
    workers: int = 1,
    allowed_hosts: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    docker_probe: Callable[[], tuple[bool, str]] | None = None,
    llm_factory: Callable[[str], LLM] = make_llm,
) -> FastAPI:
    """`allowed_hosts` turns on the Host check (the CLI always passes it); tests leave it off."""
    store = RunStore(db)
    catalog = Catalog.build(list(repos or []))
    models = model_options(env)
    probe = docker_probe or DockerProbe()
    manager = RunManager(store, settings, workers=workers, llm_factory=llm_factory)
    csrf = secrets.token_urlsafe(24)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        manager.recover()
        yield
        await asyncio.to_thread(manager.shutdown)

    app = FastAPI(title="issue-to-pr", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    if allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
    app.state.manager = manager
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(
        csrf=csrf,
        version=__version__,
        stand_in_only=all(m.stand_in for m in models),
        status_label=lambda s: (s or "").replace("_", " "),
        # Templates write every link as the app's path, through this; the static replay maps them to files.
        link=lambda path: path,
        replay=None,
    )

    def load(run_id: str) -> tuple[dict, list[dict]]:
        run = store.run(run_id)
        if run is None:
            raise HTTPException(404, f"There is no run {run_id}.")
        return run, store.steps(run_id)

    def check_form(request: Request, form: Mapping[str, Any]) -> None:
        origin = request.headers.get("origin")
        if origin and origin != "null" and urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(403, "This form was sent from another site, so it was refused.")
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf):
            raise HTTPException(403, "This form has expired. Reload the page and send it again.")

    def new_run_page(request: Request, values: Mapping[str, str], errors: dict[str, str], status: int = 200) -> HTMLResponse:
        docker = probe()
        ctx = {
            "catalog": catalog,
            "models": models,
            "docker": docker,
            "docker_hint": docker_hint(docker),
            "values": values,
            "errors": errors,
            "efforts": EFFORTS,
            "demo": demo_issue() if catalog.demo else ("", ""),
            "has_repos_flag": bool(catalog.local),
        }
        return templates.TemplateResponse(request, "new.html", ctx, status_code=status)

    def defaults() -> dict[str, str]:
        docker_ok = probe()[0]
        values = {
            "repo": catalog.options[0].key if catalog.options else "",
            "model": default_model_key(models),
            "sandbox": "docker" if docker_ok else "local",
            "attempts": str(Limits.attempts),
            "max_usd": f"{Limits.max_usd:g}",
            "max_minutes": f"{Limits.max_minutes:g}",
            "effort": Limits.effort,
            "number": "", "title": "", "body": "",
        }
        if catalog.demo and values["repo"] == "demo":
            values["title"], values["body"] = demo_issue()
            values["number"] = "7"
        return values

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        path = request.url.path
        if path == "/healthz" or path.endswith(("/events", ".patch", ".jsonl")):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        return templates.TemplateResponse(request, "error.html", {"status": exc.status_code, "message": exc.detail}, status_code=exc.status_code)

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, **configuration(models, probe(), catalog),
                "active_runs": len(store.runs_with_status(*LIVE))}

    @app.get("/", response_class=HTMLResponse)
    def register(request: Request):
        runs = store.runs()
        rows = register_rows(runs, store.last_verdicts(), time.time())
        return templates.TemplateResponse(request, "register.html", {"runs": rows})

    @app.get("/runs/new", response_class=HTMLResponse)
    def new_run(request: Request):
        return new_run_page(request, defaults(), {})

    @app.post("/runs")
    async def start_run(request: Request):
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        check_form(request, form)
        req, errors = parse_form(form, catalog, models, probe())
        if req is None:
            return new_run_page(request, {**defaults(), **form}, errors, status=400)
        run_id = manager.submit(req)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/runs/{run_id}/stop")
    async def stop_run(request: Request, run_id: str):
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        check_form(request, form)
        run, _ = load(run_id)
        if run["status"] in LIVE and not manager.stop(run_id):
            raise HTTPException(409, "This run was not started by this server, so it cannot be stopped from here.")
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def sheet(request: Request, run_id: str):
        run, steps = load(run_id)
        ctx = sheet_context(run, steps)
        ctx["managed"] = manager.is_managed(run_id)
        ctx["stopping"] = manager.stopping(run_id)
        ctx["ahead"] = manager.queued_ahead(run_id)
        return templates.TemplateResponse(request, "run.html", ctx)

    @app.get("/runs/{run_id}/events")
    def events(run_id: str, after: int = 0):
        run, steps = load(run_id)
        ctx = build_sheet(run, steps)
        counts = {v.key: v.events for v in ctx["views"]}
        return JSONResponse({
            "status": run["status"],
            "phase": ctx["phase"],
            "stopping": manager.stopping(run_id),
            "counts": counts,
            "events": [asdict(e) for e in ctx["events"] if e.seq > after],
        })

    @app.get("/runs/{run_id}/change.patch")
    def patch(run_id: str):
        run, steps = load(run_id)
        result = build_sheet(run, steps)["result"]
        text = result.get("patch") or result.get("diff") or ""
        if not text.strip():
            raise HTTPException(404, "This run has no change to download.")
        number = run.get("issue_number")
        name = f"issue-{number}-{run_id}.patch" if number else f"{run_id}.patch"
        return PlainTextResponse(text, media_type="text/x-diff; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/runs/{run_id}/trajectory.jsonl")
    def trajectory(run_id: str):
        load(run_id)
        out = Path(tempfile.mkdtemp(prefix="itp-traj-")) / f"{run_id}.jsonl"
        store.export_trajectory(run_id, out)
        # The file is only needed until it has been sent.
        return FileResponse(out, media_type="application/x-ndjson", filename=out.name,
                            background=BackgroundTask(shutil.rmtree, out.parent, ignore_errors=True))

    @app.middleware("http")
    async def security_headers(request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    return app


def sheet_context(run: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    """What run.html draws for a stored run, apart from the controls of a run this server is running."""
    ctx = build_sheet(run, steps)
    ctx["split"] = side_by_side(ctx["diff"])
    draft = draft_for(run, steps, ctx["sandbox"])
    ctx["draft"] = draft
    ctx["draft_html"] = render_markdown(draft.body) if draft.body else ""
    ctx["has_patch"] = bool(ctx["result"].get("patch") or ctx["result"].get("diff"))
    ctx["wall"] = ((run.get("finished_at") or time.time()) - run["created_at"])
    return ctx


def allowed_hosts_for(host: str) -> list[str]:
    """Localhost names, plus the address the server was told to bind to if it is a specific one."""
    hosts = list(LOCAL_HOSTS)
    if host not in ("0.0.0.0", "::", "") and host not in hosts:
        hosts.append(host)
    extra = os.environ.get("ISSUE_TO_PR_ALLOWED_HOSTS", "")
    hosts += [h.strip() for h in re.split(r"[,\s]+", extra) if h.strip()]
    return hosts
