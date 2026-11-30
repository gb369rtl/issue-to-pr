"""The replay: the committed recordings build into a static site whose every link resolves."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_viewer import seeded_store

from issue_to_pr.cli import main
from issue_to_pr.viewer.app import create_viewer
from issue_to_pr.viewer.replay import (
    NOT_LIVE,
    ReplayError,
    add_grade,
    add_run,
    build_site,
    check_site,
    compact_report,
    linker,
    load,
)

DATA = Path(__file__).resolve().parents[1] / "replay" / "data"
DEMO_RUN = "20261127-174822-3ff714"


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("replay") / "_site"
    build_site(out, data_dir=DATA)
    return out


def text(site: Path, path: str) -> str:
    return (site / path).read_text(encoding="utf-8")


def test_the_committed_data_builds_every_page(site):
    _, replays = load(DATA)
    assert len(replays) == 6
    expected = ["index.html", "replay/index.html", "runs/index.html", "runs/new/index.html", "static/theme.css",
                "static/install.js", "static/fonts/red-hat-text-latin.woff2", "static/fonts/martian-mono-latin.woff2"]
    for r in replays:
        expected += [f"runs/{r.id}/index.html", f"runs/{r.id}/change.patch", f"runs/{r.id}/trajectory.jsonl"]
    for path in expected:
        assert (site / path).is_file(), path
    assert check_site(site) == []


def test_every_page_is_labelled_and_links_relatively(site):
    pages = sorted(site.rglob("*.html"))
    assert len(pages) == 10
    front = site / "index.html"  # live, so it carries the live band instead (tests/test_install_page.py)
    assert front in pages and not re.search(r'(?:href|src|action)="/', front.read_text(encoding="utf-8"))
    for page in [p for p in pages if p != front]:
        html = page.read_text(encoding="utf-8")
        band = re.search(r'<p class="replay-band"><span>([^<]+)</span>', html)
        assert band and band.group(1).endswith(f"{NOT_LIVE}."), page
        assert "Claude Opus 5.5" in band.group(1) and "27 November 2026" in band.group(1)
        assert not re.search(r'(?:href|src|action)="/', html), page
        assert "<script" not in html  # nothing in the replay pretends to be live
    assert not re.search(r"url\(\s*['\"]?/", text(site, "static/theme.css"))
    run_band = re.search(r'class="replay-band"><span>([^<]+)<', text(site, f"runs/{DEMO_RUN}/index.html")).group(1)
    assert run_band == f"Recorded run, 27 November 2026, Claude Opus 5.5, {NOT_LIVE}."


def test_each_benchmark_issue_shows_the_hidden_tests_beside_the_runners_verdict(site):
    _, replays = load(DATA)
    bench = [r for r in replays if r.grade is not None]
    assert len(bench) == 5
    register = text(site, "runs/index.html")
    assert "<th scope=\"col\">Hidden tests</th>" in register
    for r in bench:
        page = text(site, f"runs/{r.id}/index.html")
        runner = page.index('id="verdict"')
        hidden = page.index('id="hidden-tests"')
        assert runner < hidden < page.index('id="h-stages"')
        verdict_title = re.search(r'id="hidden-tests">.*?<p class="verdict-title">([^<]+)</p>', page, re.DOTALL).group(1)
        assert verdict_title == ("Resolved" if r.grade["resolved"] else "Not resolved")
        for failed in r.grade["fail_to_pass"]["failed"] + r.grade["pass_to_pass"]["failed"]:
            assert f"<li>{failed}</li>" in page
        repo, issue = r.entry["repository"], r.entry["issue"]
        assert f'href="https://github.com/{repo}/issues/{issue}"' in page
        assert f'href="https://github.com/{repo}"' in page
        assert f'href="https://github.com/{repo}/pull/{r.entry["fix_pr"]}"' in page
        assert f"({r.entry['licence']} licence)" in page
        assert f'href="https://github.com/{repo}/issues/{issue}"' in register
    resolved = {r.entry["task"] for r in bench if r.grade["resolved"]}
    assert resolved == {"geopython__pygeoapi-2338", "graphistry__pygraphistry-1277"}
    assert register.count("✓ resolved") == 2 and register.count("✕ not resolved") == 3
    # The demo is not a benchmark task, and its page says so instead of leaving the place empty.
    assert "No hidden tests" in text(site, f"runs/{DEMO_RUN}/index.html")


def test_the_held_run_and_its_draft_are_replayed_as_the_app_draws_them(site):
    page = text(site, "runs/20261127-190156-9dc4b8/index.html")
    assert "Needs review" in page and "Existing tests changed" in page
    assert "test_multi_alias_with_stage_still_rejected" in page
    assert "Pull-request draft" in page and "Fix: Cypher/GFQL" in page
    assert 'href="change.patch" download' in page and 'href="trajectory.jsonl"' in page
    patch = text(site, "runs/20261127-190156-9dc4b8/change.patch")
    assert patch.startswith("diff --git a/graphistry/compute/gfql/cypher/lowering.py")
    first = json.loads(text(site, f"runs/{DEMO_RUN}/trajectory.jsonl").splitlines()[0])
    assert first["type"] == "run" and first["id"] == DEMO_RUN and first["model"] == "claude-opus-5-5"


def test_the_new_run_form_is_shown_as_recorded_and_disabled(site):
    page = text(site, "runs/new/index.html")
    assert '<fieldset class="frozen" disabled>' in page
    assert 'method="post"' not in page and 'name="csrf"' not in page and "action=" not in page
    assert "In the replay this is not live" in page
    assert 'href="https://github.com/gb369rtl/issue-to-pr#quick-start"' in page
    assert f'href="../{DEMO_RUN}/index.html"' in page
    assert re.search(r'value="anthropic:claude-opus-5-5"[^>]*checked', page)
    assert re.search(r'value="docker" checked', page)
    assert "<option selected>high</option>" in page
    assert 'value="format_duration drops the seconds when there are also minutes or hours"' in page


def test_the_landing_page_leads_with_numbers_computed_from_the_runs(site):
    page = text(site, "replay/index.html")
    for expected in ("5 of 5", "2 of 5 (95% interval 12–77%)", "$1.38 in all, $0.28 an issue, $0.69 a resolved one",
                     "8.3 min for the agent; 13.6 min in all", "resolved in 2 attempts, 10 tool calls, $0.10, 38.5 s",
                     "docker compose up --build", "https://github.com/gb369rtl/issue-to-pr#the-problem",
                     "https://github.com/gb369rtl/issue-to-pr/blob/main/RESULTS.md"):
        assert expected in page, expected
    # Every replay is listed, each linking to its page.
    _, replays = load(DATA)
    for r in replays:
        assert f'href="../runs/{r.id}/index.html"' in page


def test_links_are_relative_to_the_page():
    link = linker("runs/x/index.html")
    assert link("/") == "../index.html"
    assert link("/replay") == "../../replay/index.html"
    assert link("/use") == "../../index.html"
    assert link("/static/theme.css") == "../../static/theme.css"
    assert link(f"/runs/{DEMO_RUN}/change.patch") == f"../{DEMO_RUN}/change.patch"
    assert linker("index.html")("/runs/new") == "runs/new/index.html"
    with pytest.raises(ReplayError):
        link("/runs/x/stop")


def test_the_link_check_finds_what_is_wrong(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "index.html").write_text(
        f'<p class="replay-band">Recorded run, {NOT_LIVE}.</p><a href="a/">dir</a><a href="#top">x</a>', encoding="utf-8")
    (tmp_path / "a" / "index.html").write_text(
        '<link href="/static/x.css"><a href="../missing.html">m</a><a href="../index.html#nowhere">n</a>'
        '<a href="https://example.org/">ok</a>', encoding="utf-8")
    (tmp_path / "s.css").write_text('@font-face { src: url("/fonts/f.woff2"); }', encoding="utf-8")
    problems = "\n".join(check_site(tmp_path))
    assert "index.html: #top" in problems
    assert "a/index.html: no replay band" in problems
    assert "absolute link /static/x.css" in problems
    assert "../missing.html does not exist" in problems
    assert "#nowhere points at an id" in problems
    assert "s.css: absolute link /fonts/f.woff2" in problems
    assert "example.org" not in problems


def test_a_run_and_a_grade_are_copied_into_the_data(tmp_path):
    store, run_id = seeded_store(tmp_path)
    data = tmp_path / "data"
    path = add_run(store, run_id, data_dir=data)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["run"] == store.run(run_id) and record["steps"] == store.steps(run_id)
    with pytest.raises(ReplayError):
        add_run(store, "20990101-000000-000000", data_dir=data)
    report = {"x__y-1": {"resolved": False, "patch_successfully_applied": True, "tests_status": {
        "FAIL_TO_PASS": {"success": ["t::a"], "failure": ["t::b"]},
        "PASS_TO_PASS": {"success": ["t::c", "t::d"], "failure": []}}}}
    assert compact_report(report) == {"x__y-1": {"resolved": False, "patch_applied": True,
                                                 "fail_to_pass": {"passed": 1, "failed": ["t::b"]},
                                                 "pass_to_pass": {"passed": 2, "failed": []}}}
    (tmp_path / "report.json").write_text(json.dumps(report), encoding="utf-8")
    graded = json.loads(add_grade([tmp_path / "report.json"], data_dir=data).read_text(encoding="utf-8"))
    assert graded["x__y-1"]["fail_to_pass"]["failed"] == ["t::b"]


def test_the_build_leaves_an_unrelated_folder_alone(tmp_path):
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ReplayError):
        build_site(tmp_path, data_dir=DATA)
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "mine"


def test_the_committed_data_is_small_and_holds_nothing_private():
    files = [p for p in DATA.rglob("*") if p.is_file()]
    assert sum(p.stat().st_size for p in files) < 2 * 1024 * 1024
    for p in files:
        body = p.read_text(encoding="utf-8")
        # /home/agent is the sandbox's own user, inside the container; no other home may appear.
        assert not re.search(r"sk-ant-|gh[pousr]_[A-Za-z0-9]{20}|/home/(?!agent/)|/Users/|@gmail|BEGIN [A-Z ]*PRIVATE KEY",
                             body), p


def test_the_cli_builds_the_site(tmp_path, capsys):
    assert main(["replay", "build", "--data", str(DATA), "--out", str(tmp_path / "site")]) == 0
    assert "10 pages" in capsys.readouterr().out


def test_the_app_keeps_its_own_paths_and_no_band(tmp_path):
    store, run_id = seeded_store(tmp_path)
    client = TestClient(create_viewer(store.path))
    for path in ("/", f"/runs/{run_id}", "/runs/new"):
        html = client.get(path).text
        assert "replay-band" not in html and "live-band" not in html and 'id="hidden-tests"' not in html
        assert "Content-Security-Policy" not in html and ">Use it<" not in html
        assert 'href="/static/theme.css"' in html
    assert 'href="/runs/new"' in client.get("/").text
    assert 'action="/runs"' in client.get("/runs/new").text
