"""A model the user runs themselves (`local:`, `compat:`) in the web app, the run's numbers and the command line.

The model server is the fake OpenAI-compatible one from test_llm_local.py, on 127.0.0.1: it answers the
bundled demo's recorded steps in the chat-completions wire format, so the run is the real one (the real
SDK, the real MCP tools, the real verdict) with no key and no network beyond localhost. What these tests
pin down: a local model is offered only when it was asked for, nothing about it ever comes from the
browser except a model name, a server that is not there is said plainly before anything is built, and a
run on it is labelled "local model, no API cost" everywhere a price would be.
"""

from __future__ import annotations

import json
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_llm_local import completion, server  # noqa: F401 - server is a fixture
from test_serve import DOCKER, NO_DOCKER, form, token, wait_for

from issue_to_pr.llm import has_credentials
from issue_to_pr.store import RunStore
from issue_to_pr.viewer.app import create_viewer
from issue_to_pr.viewer.service import Catalog, Settings, model_options, parse_form

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "demo-script.json"
FREE = "local model, no API cost"
USAGE = {"prompt_tokens": 500, "completion_tokens": 40, "total_tokens": 540}


def demo_replies() -> list:
    """The demo's recorded steps as chat completions, the way a local server would send them."""
    out = []
    for i, turn in enumerate(json.loads(SCRIPT.read_text(encoding="utf-8"))):
        calls = [{"id": f"call_{i}_{j}", "type": "function",
                  "function": {"name": name, "arguments": json.dumps(args)}}
                 for j, (name, args) in enumerate(turn.get("tool_calls", []))]
        message = {"role": "assistant", "content": turn.get("text") or None}
        if calls:
            message["tool_calls"] = calls
        out.append(completion(message, finish="tool_calls" if calls else "stop", usage=USAGE))
    return out


def closed_port_url() -> str:
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}/v1"


# ---------------------------------------------------------------- what is on offer


def test_a_local_model_is_offered_only_when_it_was_asked_for():
    assert [m.key for m in model_options({})] == ["scripted"]  # no key and no server named: not offered
    named = model_options({"LOCAL_LLM_BASE_URL": "http://localhost:1234/v1"})
    assert [m.key for m in named] == ["local:", "scripted"]
    assert named[0].needs_id and named[0].provider == "local" and named[0].free
    assert "no API cost" in named[0].detail and "LOCAL_LLM_BASE_URL" in named[0].detail
    chosen = model_options({"LLM_MODEL": "local:qwen3:8b"})
    assert [m.key for m in chosen] == ["local:qwen3:8b", "local:", "scripted"]
    assert chosen[0].spec == "local:qwen3:8b" and chosen[0].free and "(from LLM_MODEL)" in chosen[0].label
    from issue_to_pr.viewer.service import default_model_key
    assert default_model_key(chosen) == "local:qwen3:8b"

    gateway = model_options({"COMPAT_LLM_BASE_URL": "https://gateway.example/v1"})
    assert [m.key for m in gateway] == ["compat:", "scripted"] and not gateway[0].free
    assert "COMPAT_LLM_BASE_URL" in gateway[0].detail
    assert [m.key for m in model_options({"LLM_MODEL": "compat:x"})] == ["scripted"]  # no gateway address, no option

    # The key providers are still decided by their keys alone.
    assert [m.key for m in model_options({"OPENAI_API_KEY": "x"})] == ["openai:", "scripted"]


def test_the_options_agree_with_the_factorys_own_idea_of_credentials(monkeypatch):
    """has_credentials is the factory's answer; the options add only "asked for" to it for local."""
    for var in ("LOCAL_LLM_BASE_URL", "COMPAT_LLM_BASE_URL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    assert has_credentials("local") and "local:" not in [m.key for m in model_options({})]
    assert not has_credentials("compat")
    monkeypatch.setenv("COMPAT_LLM_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert has_credentials("compat") and has_credentials("openai")
    import os
    assert {m.key for m in model_options(dict(os.environ))} >= {"compat:", "openai:"}


def test_the_form_takes_a_model_name_and_nothing_else_about_the_server(demo_repo):
    catalog = Catalog.build([demo_repo])
    models = model_options({"LOCAL_LLM_BASE_URL": "http://localhost:11434/v1"})
    req, errors = parse_form(form(repo="repo", model="local:", model_id_local="qwen3:8b"), catalog, models, DOCKER)
    assert errors == {} and req.spec == "local:qwen3:8b" and req.model.free
    _, errors = parse_form(form(repo="repo", model="local:"), catalog, models, DOCKER)
    assert "Give the Local model model id" in errors["model"] or "model id" in errors["model"]
    # What a model name never holds is refused...
    for sneaky in ("qwen3 --base-url http://169.254.169.254", "x; rm -rf /", "$(id)", "a b"):
        _, errors = parse_form(form(repo="repo", model="local:", model_id_local=sneaky), catalog, models, DOCKER)
        assert "never has" in errors["model"], sneaky
    # ...and what it may hold (a URL-shaped name passes the same check as `hf.co/org/model:Q4`) is only ever the
    # `model` field of the request: the address the server calls comes from the environment, never the form.
    req, errors = parse_form(form(repo="repo", model="local:", model_id_local="http://169.254.169.254/v1"),
                             catalog, models, DOCKER)
    assert errors == {} and req.spec == "local:http://169.254.169.254/v1"
    # A key from the form is not a thing: unknown fields are ignored.
    req, _ = parse_form({**form(repo="repo", model="local:", model_id_local="m"), "base_url": "http://evil.example",
                         "api_key": "sk-x"}, catalog, models, DOCKER)
    assert req.spec == "local:m"


# ---------------------------------------------------------------- a run, end to end, from the form


@pytest.fixture
def local_app(tmp_path, server):  # noqa: F811 - the fixture, by name
    env = {"LOCAL_LLM_BASE_URL": server.url}
    app = create_viewer(tmp_path / "runs.sqlite3", docker_probe=lambda: NO_DOCKER, env=env,
                        settings=Settings(scratch=tmp_path))
    with TestClient(app) as client:
        yield client, RunStore(tmp_path / "runs.sqlite3"), server


def test_a_run_on_a_local_model_is_labelled_free_wherever_a_price_would_be(local_app):
    client, store, srv = local_app
    page = client.get("/runs/new").text
    assert "Local model: give a model id" in page and "no API cost" in page
    assert "No model key is set" not in page  # a model is on offer, so the stand-in notice is not shown
    srv.replies.extend(demo_replies())

    started = client.post("/runs", data={**form(model="local:", model_id_local="qwen3:8b"), "csrf": token(client)},
                          follow_redirects=False)
    assert started.status_code == 303, started.text
    run_id = started.headers["location"].rsplit("/", 1)[-1]
    run = wait_for(store, run_id)
    assert run["status"] == "resolved", run["reason"]
    assert (run["provider"], run["model"], run["cost_usd"]) == ("local", "qwen3:8b", 0.0)

    sheet = client.get(f"/runs/{run_id}").text
    assert FREE in sheet  # limits and the change sheet
    assert "$0.00" not in sheet and "local:qwen3:8b" in sheet
    register = client.get("/").text
    assert FREE in register and "$0.00" not in register
    assert FREE in sheet[sheet.index("Pull-request draft"):]  # the draft's own cost line

    # Only the server's address from the environment was used, and no real key went with it.
    chat = [(h, b) for path, h, b in srv.requests if path == "/v1/chat/completions"]
    assert chat and all(h["authorization"] == "Bearer not-needed" for h, _ in chat)
    assert "sk-the-users-openai-key" not in json.dumps(srv.requests)
    assert client.get("/healthz").json()["providers_with_keys"] == ["local"]


def test_a_missing_model_server_is_said_before_anything_is_built(tmp_path, monkeypatch):
    url = closed_port_url()
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    app = create_viewer(tmp_path / "runs.sqlite3", docker_probe=lambda: NO_DOCKER, env={"LOCAL_LLM_BASE_URL": url},
                        settings=Settings(scratch=tmp_path))
    store = RunStore(tmp_path / "runs.sqlite3")
    with TestClient(app) as client:
        started = client.post("/runs", data={**form(model="local:", model_id_local="qwen3:8b"), "csrf": token(client)},
                              follow_redirects=False)
        run_id = started.headers["location"].rsplit("/", 1)[-1]
        run = wait_for(store, run_id)
        assert run["status"] == "error" and run["cost_usd"] == 0.0
        assert run["reason"].startswith(f"No local model server at {url}")
        assert [s["name"] for s in store.steps(run_id)] == ["request"]  # no sandbox, no baseline, no model call
        assert "No local model server" in client.get(f"/runs/{run_id}").text
    assert list(tmp_path.glob("itp-run-*")) == []


def test_a_model_the_server_does_not_have_is_said_with_the_fix(local_app):
    client, store, srv = local_app
    started = client.post("/runs", data={**form(model="local:", model_id_local="not-pulled"), "csrf": token(client)},
                          follow_redirects=False)
    run = wait_for(store, started.headers["location"].rsplit("/", 1)[-1])
    assert run["status"] == "error"
    assert "has no model 'not-pulled'" in run["reason"] and "ollama pull not-pulled" in run["reason"]


# ---------------------------------------------------------------- the command line


def cli(demo_repo, tmp_path, model, env_url):
    import os

    return subprocess.run(
        [sys.executable, "-m", "issue_to_pr.cli", "run", "--repo", str(demo_repo), "--issue-file",
         str(demo_repo / "ISSUE.md"), "--model", model, "--sandbox", "local", "--db", str(tmp_path / "runs.sqlite3")],
        capture_output=True, text=True, timeout=300,
        env={**os.environ, "LOCAL_LLM_BASE_URL": env_url, "NO_PROXY": "127.0.0.1"})


def test_the_command_line_says_there_is_no_api_cost(demo_repo, tmp_path, server):
    server.replies.extend(demo_replies())
    done = cli(demo_repo, tmp_path, "local:qwen3:8b", server.url)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Status: resolved" in done.stdout
    assert f"Model: local:qwen3:8b ({FREE})" in done.stdout
    assert f"cost: {FREE}" in done.stdout and "$0.0000" not in done.stdout and "cost unknown" not in done.stdout
    assert re.search(r"model .*\(500 in / 40 out, no API cost\)", done.stdout)


def test_the_command_line_stops_early_when_no_server_answers(demo_repo, tmp_path):
    url = closed_port_url()
    done = cli(demo_repo, tmp_path, "local:qwen3:8b", url)
    assert done.returncode == 2
    assert f"Not started: No local model server at {url}" in done.stderr
    assert RunStore(tmp_path / "runs.sqlite3").runs() == []  # nothing was recorded or built
