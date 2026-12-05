"""The front door: the live install page, the workflow it writes, and the rules every page of the site keeps."""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

from issue_to_pr.github import workflow as wf
from issue_to_pr.llm.prices import price_for
from issue_to_pr.viewer.replay import NOT_LIVE, ReplayError, build_site, check_site, load, measured

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "replay" / "data"
SCRIPT = ROOT / "src" / "issue_to_pr" / "viewer" / "static" / "install.js"


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("site") / "_site"
    build_site(out, data_dir=DATA)
    return out


@pytest.fixture(scope="module")
def page(site) -> str:
    return (site / "index.html").read_text(encoding="utf-8")


def parse(text: str) -> dict:
    data = yaml.safe_load(text)
    if True in data:  # YAML 1.1 reads `on` as true; GitHub reads it as "on"
        data["on"] = data.pop(True)
    return data


def test_the_front_door_is_live_and_says_so(page):
    band = re.search(r'<p class="live-band"><span>(.+?)</span>', page, re.DOTALL)
    assert band and "Live." in band.group(1) and "Nothing on this page is a recording" in band.group(1)
    assert 'class="replay-band"' not in page and NOT_LIVE not in page


def test_use_it_comes_first_then_a_recorded_run_then_run_it_yourself(page):
    heads = re.findall(r'<h2 id="([^"]+)">([^<]+)</h2>', page)
    order = [text for _, text in heads]
    assert order[0] == "Use it on your repository"
    assert order.index("See a recorded run") > 0 and order.index("Run it yourself") > order.index("See a recorded run")
    assert 'href="replay/index.html"' in page  # the replay, one click away
    assert "docker compose up --build" in page


def test_the_page_shows_the_exact_workflow_and_the_template_it_is_filled_from(page):
    shown = html.unescape(re.search(r'<pre class="md-source workflow" id="workflow-text"[^>]*>(.*?)</pre>', page,
                                    re.DOTALL).group(1))
    assert shown == wf.render()
    template = html.unescape(re.search(r'<template id="workflow-template">(.*?)</template>', page, re.DOTALL).group(1))
    assert template == wf.TEMPLATE
    download = re.search(r'id="download-workflow" href="data:text/yaml;charset=utf-8,([^"]+)"', page).group(1)
    assert unquote(html.unescape(download)) == wf.render()
    data = parse(shown)
    assert data["permissions"] == {"contents": "write", "pull-requests": "write", "issues": "write"}
    assert data["jobs"]["fix"]["steps"][0]["with"]["anthropic-api-key"] == "${{ secrets.ANTHROPIC_API_KEY }}"


def test_the_form_offers_the_three_models_with_haiku_first_and_the_cap(page):
    models = re.findall(r'<input type="radio" name="model" value="([^"]+)"( checked)?>', page)
    assert [m for m, _ in models] == ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
    assert models[0][1] == " checked" and not any(c for _, c in models[1:])
    assert 'id="max_usd" name="max_usd" type="text" inputmode="decimal" value="0.50"' in page
    assert re.search(r"<option selected>high</option>", page)
    assert 'id="label" name="label" type="text" value="issue-to-pr"' in page


def test_the_setup_steps_and_the_costs_are_the_real_ones(page):
    text = html.unescape(re.sub(r"<[^>]+>", "", page))
    for step in ("Add the workflow", ".github/workflows/issue-to-pr.yml", "Add your key as a secret", "ANTHROPIC_API_KEY",
                 "Let Actions open pull requests", "Allow GitHub Actions to create and approve pull requests"):
        assert step in text, step
    for model in wf.MODELS:
        price = price_for("anthropic", model)
        row = re.search(rf"<code class=\"hint-inline\">{model}</code></span></td>(.*?)</tr>", page, re.DOTALL).group(1)
        assert [f"${price[k]:.2f}" for k in ("input", "output", "cache_read")] == re.findall(r"\$\d+\.\d\d", row)
    for promise in ("Push to your default branch, merge, or approve anything.", "issue-to-pr/issue-N",
                    "GitHub does not start workflows for a pull request opened with a workflow"):
        assert promise in text, promise


def test_the_recorded_runs_it_points_at_exist(site, page):
    _, replays = load(DATA)
    links = [link for link in re.findall(r'href="(runs/[^"]+/index\.html)"', page) if not link.startswith("runs/new/")]
    assert len(links) == 3 and all((site / link).is_file() for link in links)
    resolved = {r.id for r in replays if r.grade and r.grade["resolved"]}
    assert len({link.split("/")[1] for link in links} & resolved) == 2


def test_every_page_has_a_content_security_policy_and_no_third_party_script(site):
    for path in sorted(site.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        found = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', text)
        assert found, path
        policy = html.unescape(found.group(1))  # the browser reads the attribute with its entities decoded
        scripts = re.findall(r"<script\b[^>]*>", text)
        if path.name == "index.html" and path.parent == site:
            assert "script-src 'self'" in policy and "'unsafe-inline'" not in policy
            assert "connect-src 'none'" in policy
            assert scripts == ['<script src="static/install.js" defer>'] and 'style="' not in text
        else:
            assert "script-src" not in policy and scripts == [], path  # replays run nothing
    assert check_site(site) == []


def test_the_link_check_keeps_live_and_replay_pages_apart(tmp_path):
    csp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">'
    (tmp_path / "index.html").write_text(f'{csp}<p class="replay-band">Recorded, {NOT_LIVE}.</p>', encoding="utf-8")
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "index.html").write_text(
        f'<p class="live-band">Live.</p><script src="https://cdn.example/x.js"></script><script>alert(1)</script>',
        encoding="utf-8")
    problems = "\n".join(check_site(tmp_path))
    assert "index.html: a live page without the live band" in problems
    assert "index.html: a live page carries the replay band" in problems
    assert "r/index.html: no replay band" in problems
    assert "r/index.html: no Content-Security-Policy" in problems
    assert "r/index.html: a third-party script https://cdn.example/x.js" in problems
    assert "r/index.html: an inline script" in problems


CASES = [
    {},
    {"label": "agent:fix", "model": "claude-opus-5-5", "effort": "xhigh", "max_usd": "1.5",
     "test_command": "python -m pytest -k 'not slow' -q"},
    {"label": "needs fix", "max_usd": "0.05", "test_command": 'pytest "tests/a b" # x'},
    {"label": "it's"}, {"label": "fix: now"}, {"label": "x #y"}, {"label": "a" * 51},
    {"max_usd": "0.125"}, {"max_usd": "100"}, {"max_usd": "0"}, {"max_usd": "abc"},
    {"test_command": "a\nb"}, {"model": "claude-fable-5-2"}, {"effort": "extreme"},
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_script_writes_the_same_file_and_refuses_the_same_values_as_the_cli():
    defaults = {"label": wf.DEFAULT_LABEL, "model": wf.DEFAULT_MODEL, "effort": wf.DEFAULT_EFFORT,
                "max_usd": wf.DEFAULT_MAX_USD, "test_command": "", "ref": wf.DEFAULT_REF}
    cases = [{**defaults, **c} for c in CASES]
    program = (
        "const m = require(process.argv[1]);"
        "const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "const out = input.cases.map(v => { const p = m.problems(v);"
        " return {problems: Object.keys(p).sort(), text: Object.keys(p).length ? null : m.render(input.template, v)}; });"
        "process.stdout.write(JSON.stringify(out));"
    )
    done = subprocess.run(["node", "-e", program, str(SCRIPT)], input=json.dumps({"cases": cases, "template": wf.TEMPLATE}),
                          capture_output=True, text=True, check=True)
    for case, js in zip(cases, json.loads(done.stdout), strict=True):
        values = wf.WorkflowValues(**case)
        expected = sorted(wf.problems(values))
        assert js["problems"] == expected, case
        assert js["text"] == (None if expected else wf.render(values)), case


SMOKE = ROOT / "results" / "action-smoke-2026-11-30"


def test_the_measured_action_run_is_quoted_from_its_committed_trajectory(page, tmp_path):
    run = json.loads((SMOKE / "trajectory.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert run["model"] == "claude-haiku-5-5" and run["status"] == "resolved"
    cell = re.search(r"Measured: the bundled demo issue, through the GitHub Action, Claude Haiku 5.5, high effort"
                     r'</span><span class="value">([^<]+)<', page)
    assert cell and cell.group(1) == f"${run['cost_usd']:.4f}"
    manifest = json.loads((DATA / "replays.json").read_text(encoding="utf-8"))
    with pytest.raises(ReplayError, match="needs its trajectory"):
        measured({"measured": [{"what": "x", "trajectory": "missing.jsonl"}]}, tmp_path)
    assert measured(manifest, DATA)[0]["cost"] == cell.group(1)


def test_the_kept_action_run_holds_nothing_private():
    files = sorted(p for p in SMOKE.iterdir() if p.is_file())
    assert {p.name for p in files} >= {"trajectory.jsonl", "change.patch", "summary.md", "log.txt", "comments.json"}
    for p in files:
        body = p.read_text(encoding="utf-8")
        assert not re.search(r"sk-ant-|budget-gate|gh[pousr]_[A-Za-z0-9]{8}|/home/(?!agent/)|/Users/|@gmail|"
                             r"BEGIN [A-Z ]*PRIVATE KEY", body), p


def test_the_your_own_ai_tool_section_shows_each_engine_with_its_exact_workflow(page):
    heads = [text for _, text in re.findall(r'<h2 id="([^"]+)">([^<]+)</h2>', page)]
    assert heads.index("Use it with your own AI tool") == heads.index("Use it on your repository") + 1
    section = page[page.index('id="h-own-tool"'):page.index('id="h-cost"')]
    assert "engine: api" in section  # the form above, the default
    for engine, secret, rule_url in (("claude-cli", "CLAUDE_CODE_OAUTH_TOKEN", "https://code.claude.com/docs/en/legal-and-compliance"),
                                     ("codex-cli", "OPENAI_API_KEY", "https://learn.chatgpt.com/docs/auth/ci-cd-auth")):
        block = section[section.index(f'id="engine-{engine}"'):]
        shown = html.unescape(re.search(r'<pre class="md-source workflow"[^>]*>(.*?)</pre>', block, re.DOTALL).group(1))
        assert shown == wf.render(wf.WorkflowValues(engine=engine))
        step = parse(shown)["jobs"]["fix"]["steps"][0]["with"]
        assert step["engine"] == engine and "anthropic-api-key" not in step
        assert f"${{{{ secrets.{secret} }}}}" in shown and f'href="{rule_url}"' in block
    text = html.unescape(re.sub(r"<[^>]+>", "", section))
    assert "claude setup-token" in text and "Do not use this workflow for public or open-source repositories" in text
    assert "--engine claude-cli" in text and "--engine codex-cli" in text
    assert "uv run issue-to-pr watch OWNER/REPO --engine claude-cli" in text
    assert "issue-to-pr run https://github.com/OWNER/REPO/issues/7" in text
    assert "never reads a CLI's login or credential files" in text
    assert "/plugin marketplace add gb369rtl/issue-to-pr" in text and "/plugin install issue-to-pr@issue-to-pr" in text
    assert "uvx --from git+https://github.com/gb369rtl/issue-to-pr issue-to-pr-mcp" in text
    assert "`" not in html.unescape(re.sub(r"<pre.*?</pre>", "", section, flags=re.DOTALL).replace("<code>", "").replace("</code>", ""))
    assert "<code>claude setup-token</code>" in section  # a backtick in a sentence is code, not a stray mark
    assert "--model local:qwen3:8b" in text and "LOCAL_LLM_BASE_URL" in text and "local model, no API cost" in text
    assert "Experimental" in text and "gb369rtl/issue-to-pr#a-model-you-run-yourself-local-and-compat-experimental" in section


def readme_anchors() -> set[str]:
    """GitHub's anchors for the README's headings: lower case, punctuation dropped, spaces as hyphens."""
    out = set()
    for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            text = line.lstrip("#").strip().lower()
            out.add(re.sub(r"[^\w\- ]", "", text).replace(" ", "-"))
    return out


def test_every_readme_anchor_the_site_and_the_docs_link_to_exists(site):
    anchors = readme_anchors()
    assert "quick-start" in anchors
    linked = set()
    for page in site.rglob("*.html"):
        linked |= set(re.findall(r'href="https://github\.com/gb369rtl/issue-to-pr#([^"]+)"', page.read_text(encoding="utf-8")))
    for doc in (ROOT / "README.md", ROOT / "docs" / "market-gaps.md"):
        linked |= set(re.findall(r"\]\((?:\.\./README\.md)?#([a-z0-9-]+)\)", doc.read_text(encoding="utf-8")))
    assert linked and linked <= anchors, sorted(linked - anchors)
