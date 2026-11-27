"""Starting runs from the web app: the form, the allowlist, the models on offer, the queue and the routes."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from issue_to_pr.cli import main
from issue_to_pr.llm import ScriptedLLM, Turn, make_llm
from issue_to_pr.sandbox.docker import docker_available
from issue_to_pr.store import RunStore
from issue_to_pr.viewer.app import create_viewer
from issue_to_pr.viewer.service import (
    DEFAULT_MODEL,
    Catalog,
    Limits,
    RunManager,
    RunRequest,
    Settings,
    default_model_key,
    model_options,
    parse_form,
)

NO_DOCKER = (False, "no Docker daemon is reachable")
DOCKER = (True, "Docker Engine 29")


def form(**over: str) -> dict[str, str]:
    base = {
        "repo": "demo", "number": "7", "title": "format_duration drops the seconds",
        "body": "format_duration(90) gives 1m", "model": "scripted", "sandbox": "local",
        "attempts": "3", "max_usd": "5", "max_minutes": "20", "effort": "high",
    }
    return {**base, **over}


def wait_for(store: RunStore, run_id: str, timeout: float = 120) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        run = store.run(run_id)
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.2)
    raise AssertionError(f"run {run_id} did not finish: {store.run(run_id)}")


# ---------------------------------------------------------------- options


def test_models_on_offer_follow_the_keys_in_the_environment():
    assert [m.key for m in model_options({})] == ["scripted"]
    assert default_model_key(model_options({})) == "scripted"

    with_key = model_options({"ANTHROPIC_API_KEY": "x"})
    assert [m.key for m in with_key] == [DEFAULT_MODEL, "scripted"]
    assert default_model_key(with_key) == "anthropic:claude-opus-5-5"

    others = model_options({"OPENAI_API_KEY": "x", "GEMINI_API_KEY": "y", "LLM_MODEL": "openai:some-model"})
    assert [m.key for m in others] == ["openai:some-model", "openai:", "gemini:", "scripted"]
    assert others[1].needs_id and default_model_key(others) == "openai:some-model"
    # LLM_MODEL naming a provider with no key is not offered.
    assert [m.key for m in model_options({"LLM_MODEL": "openai:x"})] == ["scripted"]


def test_the_catalog_takes_only_git_repositories(demo_repo, tmp_path):
    catalog = Catalog.build([demo_repo, demo_repo])
    assert [o.key for o in catalog.options] == ["demo", "repo"]
    local = catalog.get("repo")
    assert local.path == demo_repo.resolve() and local.branch == "main" and len(local.head) == 12
    (tmp_path / "plain").mkdir()
    with pytest.raises(ValueError, match="not a git repository"):
        Catalog.build([tmp_path / "plain"])
    with pytest.raises(ValueError, match="top folder"):
        Catalog.build([demo_repo / "durations"])


# ---------------------------------------------------------------- the form


def test_a_valid_form_becomes_a_request(demo_repo):
    catalog = Catalog.build([demo_repo])
    req, errors = parse_form(form(number="#12", max_usd="2.5"), catalog, model_options({}), NO_DOCKER)
    assert errors == {}
    assert req.issue.number == 12 and req.issue.title == "format_duration drops the seconds"
    assert req.spec.startswith("scripted:") and req.spec.endswith("demo-script.json")
    assert req.budget.max_usd == 2.5 and req.budget.max_attempts == 3 and req.sandbox == "local"


@pytest.mark.parametrize(
    ("over", "field", "words"),
    [
        ({"repo": "/etc"}, "repo", "listed repositories"),
        ({"title": "  "}, "title", "title"),
        ({"body": ""}, "body", "what you expected"),
        ({"number": "seven"}, "number", "whole number"),
        ({"model": "anthropic:claude-opus-5-5"}, "model", "listed models"),
        ({"sandbox": "docker"}, "sandbox", "Docker is not available here (no Docker daemon is reachable)"),
        ({"sandbox": "chroot"}, "sandbox", "Choose a sandbox"),
        ({"attempts": "9"}, "attempts", "between 1 and 5"),
        ({"max_usd": "lots"}, "max_usd", "must be a number"),
        ({"repo": "repo"}, "model", "only knows the demo issue"),
    ],
)
def test_the_form_explains_what_is_wrong(demo_repo, over, field, words):
    req, errors = parse_form(form(**over), Catalog.build([demo_repo]), model_options({}), NO_DOCKER)
    assert req is None
    assert words in errors[field]


def test_a_provider_without_a_default_needs_a_model_id(demo_repo):
    models = model_options({"OPENAI_API_KEY": "x"})
    catalog = Catalog.build([demo_repo])
    _, errors = parse_form(form(repo="repo", model="openai:"), catalog, models, DOCKER)
    assert "model id" in errors["model"]
    _, errors = parse_form(form(repo="repo", model="openai:", model_id_openai="x; rm -rf /"), catalog, models, DOCKER)
    assert "never has" in errors["model"]
    req, errors = parse_form(form(repo="repo", model="openai:", model_id_openai="gpt-test", sandbox="docker"), catalog, models, DOCKER)
    assert errors == {} and req.spec == "openai:gpt-test" and req.sandbox == "docker"


# ---------------------------------------------------------------- the queue


def blocking_factory(gate: threading.Event):
    """A model whose first answer waits for `gate`; it then lists the directory forever."""

    def factory(spec: str):
        if spec.startswith("scripted:"):
            return ScriptedLLM(lambda request: (gate.wait(30), Turn(tool_calls=[("list_dir", {})]))[1])
        return make_llm(spec)

    return factory


def request_for(catalog: Catalog, **over: str) -> RunRequest:
    req, errors = parse_form(form(**over), catalog, model_options({}), NO_DOCKER)
    assert errors == {}
    return req


def test_queued_and_running_runs_can_be_stopped(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    gate = threading.Event()
    manager = RunManager(store, Settings(scratch=tmp_path), workers=1, llm_factory=blocking_factory(gate))
    catalog = Catalog.build([])
    first = manager.submit(request_for(catalog))
    second = manager.submit(request_for(catalog))
    assert store.run(second)["status"] == "queued" and manager.queued_ahead(second) == 1

    assert manager.stop(second)
    assert store.run(second)["status"] == "stopped" and "before it started" in store.run(second)["reason"]

    # Once the agent has started, stop it while its first model call is still waiting.
    end = time.monotonic() + 60
    while not any(s["kind"] == "config" for s in store.steps(first)) and time.monotonic() < end:
        time.sleep(0.1)
    assert manager.stop(first) and manager.stopping(first)
    gate.set()
    run = wait_for(store, first)
    assert run["status"] == "stopped" and run["reason"] == "stopped on request before it finished"
    # The record is final before the worker has removed its scratch copy; wait for the worker too.
    end = time.monotonic() + 30
    while manager.is_managed(first) and time.monotonic() < end:
        time.sleep(0.05)
    assert not manager.is_managed(first)
    assert list(tmp_path.glob("itp-run-*")) == []  # the scratch copies are gone
    manager.shutdown()


def test_an_error_becomes_a_sentence(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    manager = RunManager(store, Settings(scratch=tmp_path), llm_factory=lambda spec: ScriptedLLM([]))
    run_id = manager.submit(request_for(Catalog.build([])))
    end = time.monotonic() + 60
    while store.run(run_id)["status"] in ("queued", "running") and time.monotonic() < end:
        time.sleep(0.01)
    # Read the moment the status changes: the sentence is stored in the same write, so no raw
    # exception name ever shows first.
    run = store.run(run_id)
    assert run["status"] == "error"
    assert run["reason"] == "The scripted stand-in ran out of steps. It only knows the demo issue's fix, so it could not go on."
    assert json.loads(run["result_json"])["error"].startswith("ScriptExhausted")
    manager.shutdown()


def test_runs_left_behind_by_an_earlier_server_are_marked_stopped(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite3")
    mine = store.start_run(repository="demo-repo", issue_number=1, issue_title="t", base_commit="", provider="scripted", model="m")
    store.add_step(mine, 1, 0, "setup", "request", arguments={"origin": "viewer"})
    cli = store.start_run(repository="demo-repo", issue_number=2, issue_title="t", base_commit="", provider="scripted", model="m")
    with TestClient(create_viewer(tmp_path / "runs.sqlite3", docker_probe=lambda: NO_DOCKER, env={})):
        pass
    assert store.run(mine)["status"] == "stopped" and "restarted" in store.run(mine)["reason"]
    assert store.run(cli)["status"] == "running"  # a command-line run may still be going


# ---------------------------------------------------------------- the routes


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    app = create_viewer(tmp_path / "runs.sqlite3", docker_probe=lambda: NO_DOCKER, env={},
                        settings=Settings(scratch=tmp_path))
    with TestClient(app) as client:
        yield client, RunStore(tmp_path / "runs.sqlite3")


def token(client: TestClient) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/runs/new").text).group(1)


def test_the_new_run_page_says_what_is_available(app_client):
    client, _ = app_client
    page = client.get("/runs/new").text
    assert "Bundled demo" in page and "Scripted stand-in" in page
    assert "No model key is set" in page
    assert "Not available: no Docker daemon is reachable" in page and 'value="docker" disabled' in page
    assert "Local: isolates nothing" in page
    assert "start the server with <code>--repos PATH</code>" in page
    assert "format_duration drops the seconds when there are also minutes or hours" in page  # the demo issue


def test_forms_from_elsewhere_are_refused(app_client):
    client, _ = app_client
    assert client.post("/runs", data=form()).status_code == 403
    refused = client.post("/runs", data={**form(), "csrf": token(client)}, headers={"Origin": "http://evil.example"})
    assert refused.status_code == 403 and "another site" in refused.text


def test_an_invalid_form_comes_back_with_sentences(app_client):
    client, store = app_client
    page = client.post("/runs", data={**form(title="", sandbox="docker"), "csrf": token(client)})
    assert page.status_code == 400
    assert "The run did not start." in page.text and "Give the issue a title." in page.text
    assert "Docker is not available here" in page.text
    assert store.runs() == []


def test_a_run_started_from_the_form_ends_with_a_verdict_a_patch_and_a_draft(app_client):
    client, store = app_client
    started = client.post("/runs", data={**form(), "csrf": token(client)}, follow_redirects=False)
    assert started.status_code == 303
    run_id = started.headers["location"].rsplit("/", 1)[-1]
    first = client.get(f"/runs/{run_id}").text
    assert "Model: scripted stand-in." in first and "Sandbox: local, nothing isolated." in first
    assert " / None" not in first

    run = wait_for(store, run_id)
    assert run["status"] == "resolved", run["reason"]
    page = client.get(f"/runs/{run_id}").text
    for text in ("Verified", "a fresh copy on this machine", "Pull-request draft",
                 "Fix #7: format_duration drops the seconds", "Download .patch", "baseline 15 passed"):
        assert text in page, text
    patch = client.get(f"/runs/{run_id}/change.patch")
    assert patch.status_code == 200 and patch.headers["content-disposition"] == f'attachment; filename="issue-7-{run_id}.patch"'
    assert patch.text.startswith("diff --git") and "+    if secs or not parts:" in patch.text

    events = client.get(f"/runs/{run_id}/events").json()
    assert events["status"] == "resolved" and events["counts"]["issue"] == 4
    assert [e["zone"] for e in events["events"]][:4] == ["A1", "A2", "A3", "A4"]

    register = client.get("/").text
    assert run_id in register and "✓ verified" in register and "stand-in" in register and "$0.00" in register


def test_a_failed_run_shows_the_comment_it_would_post(app_client):
    client, store = app_client
    run_id = store.start_run(repository="demo-repo", issue_number=3, issue_title="t", base_commit="abc",
                             provider="scripted", model="demo-script.json")
    store.add_step(run_id, 1, 1, "verify", "submit", arguments={}, result=json.dumps(
        {"passed": False, "problem": "The reproducing test x already passes on the unfixed code.", "details": {"stage": "reproduce"}}))
    store.finish_run(run_id, status="failed", reason="The reproducing test x already passes on the unfixed code.", attempts=1, cost_usd=0.0,
                     result_json={"submission": {"attempt": 1, "plan": "<b>plan</b>", "reproducing_test": "x", "summary": ""}})
    page = client.get(f"/runs/{run_id}").text
    assert "Not verified" in page and "Comment draft" in page
    assert "could not produce a verified fix" in page and "label has been removed" not in page
    assert "&lt;b&gt;plan&lt;/b&gt;" in page
    assert client.get(f"/runs/{run_id}/change.patch").status_code == 404
    register = client.get("/").text
    assert "✕ test already passes" in register and 'title="The reproducing test x already passes on the unfixed code."' in register


def test_health_names_providers_never_keys(app_client):
    client, _ = app_client
    health = client.get("/healthz")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "ok" and data["docker"] == {"available": False, "detail": "no Docker daemon is reachable"}
    assert "sk-test" not in health.text


def test_unknown_hosts_are_refused(tmp_path):
    app = create_viewer(tmp_path / "runs.sqlite3", allowed_hosts=["127.0.0.1", "localhost"], docker_probe=lambda: NO_DOCKER, env={})
    assert TestClient(app, base_url="http://127.0.0.1:8080").get("/healthz").status_code == 200
    assert TestClient(app, base_url="http://rebound.example:8080").get("/healthz").status_code == 400


def test_stopping_a_run_this_server_did_not_start_is_refused(app_client):
    client, store = app_client
    run_id = store.start_run(repository="r", issue_number=1, issue_title="t", base_commit="", provider="scripted", model="m")
    answer = client.post(f"/runs/{run_id}/stop", data={"csrf": token(client)})
    assert answer.status_code == 409 and "not started by this server" in answer.text
    assert "can only be stopped there" in client.get(f"/runs/{run_id}").text


def test_serve_refuses_a_folder_that_is_not_a_repository(tmp_path, capsys):
    assert main(["serve", "--db", str(tmp_path / "r.sqlite3"), "--repos", str(tmp_path)]) == 2
    assert "not a git repository" in capsys.readouterr().err


def test_limits_defaults_match_the_command_line():
    assert (Limits.attempts, Limits.max_usd, Limits.max_minutes) == (3, 5.0, 20.0)
    assert Path(__file__).parents[1].joinpath("examples", "demo-script.json").is_file()


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker is not running")
def test_a_docker_run_from_the_form_is_verified_in_a_fresh_container(tmp_path):
    app = create_viewer(tmp_path / "runs.sqlite3", env={}, settings=Settings(scratch=tmp_path))
    with TestClient(app) as client:
        started = client.post("/runs", data={**form(sandbox="docker"), "csrf": token(client)}, follow_redirects=False)
        assert started.status_code == 303
        run_id = started.headers["location"].rsplit("/", 1)[-1]
        store = RunStore(tmp_path / "runs.sqlite3")
        run = wait_for(store, run_id, timeout=1500)
        assert run["status"] == "resolved", run["reason"]
        page = client.get(f"/runs/{run_id}").text
        assert "The runner replayed the patch in a fresh container" in page
        assert "Sandbox: local" not in page and "a fresh container built from base commit" in page
        setup = {s["name"]: s for s in store.steps(run_id) if s["kind"] == "setup"}
        assert json.loads(setup["image"]["arguments"])["image"].startswith("itp-demo:")


def test_inside_the_container_a_missing_docker_is_explained():
    from issue_to_pr.viewer.service import docker_hint

    assert docker_hint(NO_DOCKER, {}) == ""
    assert docker_hint(DOCKER, {"ISSUE_TO_PR_IN_CONTAINER": "1"}) == ""
    assert "on purpose" in docker_hint(NO_DOCKER, {"ISSUE_TO_PR_IN_CONTAINER": "1"})
    assert "DOCKER_GID" in docker_hint((False, "permission denied on the Docker socket"), {"ISSUE_TO_PR_IN_CONTAINER": "1"})
