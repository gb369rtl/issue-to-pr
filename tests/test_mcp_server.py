"""issue-to-pr's own MCP server, for a developer's Claude Code, Codex or Cursor: triage_issue and verify_branch.

The developer's own agent does the reasoning on their own plan; these tools do the deterministic part
(the readiness rules, and the outside verdict in a fresh sandbox). Called in-process through a real
MCP client session.
"""

from __future__ import annotations

import asyncio
import subprocess

from conftest import git
from mcp import Client
from test_agent_loop import FIX, REPRO, TEST_ID

from issue_to_pr.mcp_server import build_server


def call(tool: str, arguments: dict):
    async def go():
        async with Client(build_server()) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(go())


def test_it_lists_its_tools_with_honest_annotations():
    async def go():
        async with Client(build_server()) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    tools = asyncio.run(go())
    assert set(tools) == {"triage_issue", "verify_branch", "verify_pull_request"}
    triage = tools["triage_issue"].annotations
    assert triage.read_only_hint is True and triage.open_world_hint is False and triage.destructive_hint is False
    verify = tools["verify_branch"].annotations
    # It builds a sandbox image (which downloads dependencies) and runs the repository's tests in it.
    assert verify.read_only_hint is False and verify.destructive_hint is False and verify.open_world_hint is True
    assert "untrusted" in tools["triage_issue"].description.lower() or "outside" in tools["triage_issue"].description


def test_triage_scores_an_issue_against_the_repository(demo_repo):
    result = call("triage_issue", {"title": "format_duration drops the seconds",
                                   "body": "`format_duration(90)` returns '1m'; I expected '1m30s'.",
                                   "repo_path": str(demo_repo)})
    data = result.structured_content
    assert not result.is_error and data["ready"] and data["score"] == 100 and data["tests_found"]
    assert "came from outside" in data["note"]
    vague = call("triage_issue", {"title": "Bug", "body": "it is broken", "repo_path": str(demo_repo)}).structured_content
    assert not vague["ready"] and "smallest input that shows the bug" in vague["comment"]


def test_triage_refuses_a_path_that_is_not_a_repository(tmp_path):
    result = call("triage_issue", {"title": "x", "body": "y", "repo_path": str(tmp_path / "nowhere")})
    assert result.is_error and "not a directory" in "".join(getattr(b, "text", "") for b in result.content)


def test_verify_branch_runs_the_outside_verdict(demo_repo):
    git(demo_repo, "switch", "-q", "-c", "my-fix")
    subprocess.run(["git", "apply", "-"], cwd=demo_repo, input=(REPRO + FIX).encode(), check=True)
    git(demo_repo, "add", "-A")
    git(demo_repo, "commit", "-qm", "fix")
    result = call("verify_branch", {"repo_path": str(demo_repo), "branch": "my-fix", "reproducing_test": TEST_ID,
                                    "sandbox": "local"})
    data = result.structured_content
    assert not result.is_error and data["passed"] and data["results"]["reproducing_test_before"] == "failed: AssertionError"
    assert len(data["diff_sha256"]) == 64 and data["head"]


def test_verify_branch_says_plainly_when_the_branch_is_missing(demo_repo):
    result = call("verify_branch", {"repo_path": str(demo_repo), "branch": "no-such-branch", "reproducing_test": TEST_ID,
                                    "sandbox": "local"})
    assert result.is_error
    assert "no-such-branch" in "".join(getattr(b, "text", "") for b in result.content)


def test_the_server_answers_over_stdio_as_the_console_script_runs_it():
    import sys

    from mcp import StdioServerParameters

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "issue_to_pr.mcp_server"])
        async with Client(params) as client:
            return [t.name for t in (await client.list_tools()).tools]

    assert sorted(asyncio.run(go())) == ["triage_issue", "verify_branch", "verify_pull_request"]


def test_the_plugin_and_its_marketplace_follow_the_documented_schema():
    """Checked against code.claude.com/docs/en/plugins-reference and /plugins/marketplace-reference (2026-12-01).
    `claude plugin validate` is the authoritative check; it is listed in the README for a maintainer to run."""
    import json
    import re
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    market = json.loads((root / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert {"name", "owner", "plugins"} <= set(market) and market["owner"]["name"]
    ident = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    assert ident.match(market["name"]) and not market["name"].startswith(("claude", "anthropic"))
    known_market = {"$schema", "name", "owner", "plugins", "description", "version", "metadata"}
    assert set(market) <= known_market
    [entry] = market["plugins"]
    assert ident.match(entry["name"]) and entry["source"].startswith("./") and ".." not in entry["source"]
    plugin = root / entry["source"]
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    known = {"name", "displayName", "version", "description", "author", "homepage", "repository", "license",
             "keywords", "mcpServers", "skills"}
    assert set(manifest) <= known and re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", manifest["name"])
    assert manifest["author"]["name"] and manifest["version"] and manifest["description"]
    assert not (plugin / "CLAUDE.md").exists() and not (plugin / "bin").exists()
    # The MCP server it starts is this project's own console script, fetched from this repository.
    server = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["issue-to-pr"]
    scripts = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert server["command"] == "uvx" and server["args"][-1] in scripts
    assert server["args"][:2] == ["--from", "git+https://github.com/gb369rtl/issue-to-pr"]
    # The skill: frontmatter name and description, and only tools the server has.
    skill = (plugin / "skills" / "check-your-fix" / "SKILL.md").read_text(encoding="utf-8")
    front = skill.split("---")[1]
    assert "name: check-your-fix" in front and "description: " in front
    for tool in re.findall(r"`(\w+_\w+)`", skill):
        if tool in ("triage_issue", "verify_branch", "verify_pull_request", "repo_path", "reproducing_test"):
            continue
        raise AssertionError(f"the skill names `{tool}`, which the server does not have")
