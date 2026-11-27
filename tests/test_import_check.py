"""Changed Python files must compile and import, and must not call names or module attributes that do not exist.

The script (mcp_servers/import_check.py) runs in the sandbox under the
repository's own Python. These tests run it directly, then through the verdict.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import DEMO, git
from test_agent_loop import FIX, REPRO, SUBMIT

from issue_to_pr.agent.runner import Budget
from issue_to_pr.issue import Issue
from issue_to_pr.llm import ScriptedLLM, Turn
from issue_to_pr.mcp_servers import import_check
from issue_to_pr.orchestrate import solve_issue
from issue_to_pr.rules import added_lines
from issue_to_pr.sandbox.docker import docker_available
from issue_to_pr.sandbox.local import LocalSandbox
from issue_to_pr.store import RunStore

SCRIPT = Path(import_check.__file__)
ISSUE = Issue(number=7, title="format_duration drops the seconds", body="format_duration(90) gives '1m', expected '1m30s'.")


def check(root: Path, files: dict[str, list[int]]) -> dict:
    spec = {"root": str(root), "files": [{"path": p, "added": lines} for p, lines in files.items()]}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=json.dumps(spec), capture_output=True, text=True, timeout=60)
    [line] = [l for l in done.stdout.splitlines() if l.startswith(import_check.MARK)]
    return {f["path"]: f for f in json.loads(line[len(import_check.MARK):])["files"]}


def package(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


MOD = """\
import json
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from decimal import Decimal

COUNTER = 0


def good(text):
    return json.loads(text), os.path.join("a", "b")


def invented(text):
    return json.loadz(text)


def nested(text):
    return os.path.joinn("a", text)


def undefined(x):
    return helper_that_does_not_exist(x)


def bump():
    global LATER
    LATER = 1


def uses_later():
    return LATER


def annotated(x: "Decimal") -> "Decimal":
    return x


print("printed at import")
"""


def line_of(text: str, needle: str) -> int:
    return next(i for i, l in enumerate(text.splitlines(), 1) if needle in l)


def test_unknown_names_and_module_attributes_are_found_on_added_lines_only(tmp_path):
    root = package(tmp_path, {"pkg/__init__.py": "", "pkg/mod.py": MOD})
    every = list(range(1, MOD.count("\n") + 2))
    [result] = check(root, {"pkg/mod.py": every}).values()
    assert result["module"] == "pkg.mod" and result["imported"]
    found = {(p["line"], p["message"]) for p in result["problems"]}
    assert found == {
        (line_of(MOD, "json.loadz"), "json.loadz does not exist: module 'json' has no attribute 'loadz'"),
        (line_of(MOD, "os.path.joinn"), f"os.path.joinn does not exist: module '{__import__('os').path.__name__}' has no attribute 'joinn'"),
        (line_of(MOD, "helper_that_does_not_exist"), "name 'helper_that_does_not_exist' is not defined"),
    }
    # A line the patch did not add is not the patch's problem.
    [quiet] = check(root, {"pkg/mod.py": [line_of(MOD, "json.loads")]}).values()
    assert quiet["problems"] == []


def test_import_errors_and_syntax_errors_name_the_file_and_line(tmp_path):
    root = package(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/broken.py": "import json\n\nfrom pkg.missing import thing\n",
        "pkg/exits.py": "import sys\nsys.exit('no')\n",
        "pkg/bad.py": "def f(:\n    pass\n",
    })
    results = check(root, {"pkg/broken.py": [], "pkg/exits.py": [], "pkg/bad.py": []})
    assert results["pkg/broken.py"]["problems"] == [
        {"kind": "import", "line": 3, "file": "pkg/broken.py", "message": "ModuleNotFoundError: No module named 'pkg.missing'"}]
    assert results["pkg/exits.py"]["problems"][0]["kind"] == "import" and "SystemExit" in results["pkg/exits.py"]["problems"][0]["message"]
    assert results["pkg/bad.py"]["problems"][0] == {"kind": "syntax", "line": 1, "message": "SyntaxError: invalid syntax"}


def test_a_script_outside_any_package_is_compiled_and_a_neighbour_of_the_checker_never_shadows_the_repository(tmp_path):
    root = package(tmp_path, {"common.py": "VALUE = 1\n", "tool.py": "import common\nprint(common.VALUE)\n"})
    [result] = check(root, {"tool.py": [1, 2]}).values()
    # mcp_servers/ beside the checker has its own common.py; the repository's must win.
    assert result["imported"] and result["problems"] == []


def test_added_lines_follow_the_new_file_numbering():
    patch = (
        "--- a/pkg/mod.py\n+++ b/pkg/mod.py\n@@ -3,4 +3,5 @@ def f():\n"
        " a\n-b\n+B\n+C\n c\n d\n"
        "--- /dev/null\n+++ b/pkg/new.py\n@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n"
    )
    assert added_lines(patch) == {"pkg/mod.py": [4, 5], "pkg/new.py": [1, 2]}


def make_repo(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    return root


def edit(root: Path, path: str, change) -> str:
    """A patch for one file as it stands after FIX, made by applying `change` to its text."""
    old = (root / path).read_text(encoding="utf-8").replace("    if not parts:", "    if secs or not parts:")
    new = change(old)
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


UNTESTED_HELPER = lambda text: text.replace("import re\n", "import json\nimport re\n") + (  # noqa: E731
    '\n\ndef to_json(seconds: int) -> str:\n    """Not called by any test."""\n    return json.dumpz({"seconds": seconds})\n'
)


def solve(tmp_path, extra, sandbox="local"):
    root = make_repo(tmp_path)
    box = None
    if sandbox == "local":
        (tmp_path / "scratch").mkdir()
        box = LocalSandbox(repo=root, name="demo", scratch=tmp_path / "scratch")
    script = [Turn(tool_calls=[("apply_patch", {"patch": REPRO})]), Turn(tool_calls=[("apply_patch", {"patch": FIX})])]
    if extra:
        script.append(Turn(tool_calls=[("apply_patch", {"patch": edit(root, "durations/__init__.py", extra)})]))
    script.append(Turn(tool_calls=[("submit", SUBMIT)]))
    return asyncio.run(solve_issue(repo=root, issue=ISSUE, llm=ScriptedLLM(script), store=RunStore(tmp_path / "runs.sqlite3"),
                                   repository="demo", sandbox=box, budget=Budget(max_attempts=1)))


def test_a_call_to_an_api_that_does_not_exist_fails_the_verdict_even_where_no_test_reaches(tmp_path):
    outcome = solve(tmp_path, UNTESTED_HELPER)
    assert outcome.result.status == "failed" and not outcome.ready_for_pr
    # 40 lines, plus "import json", then a blank line, the def, its docstring and the return on line 45.
    assert outcome.result.reason.startswith("durations/__init__.py:45: json.dumpz does not exist")
    assert outcome.result.reason.endswith("must not use a name or a module attribute that does not exist, even where no test reaches it.")
    assert outcome.checks[-1]["stage"] == "imports"


def test_an_honest_fix_compiles_and_imports(tmp_path):
    outcome = solve(tmp_path, None)
    assert outcome.ready_for_pr, outcome.result.reason
    imports = outcome.checks[-1]["imports"]
    assert [f["path"] for f in imports["files"]] == ["durations/__init__.py"]
    assert imports["files"][0]["imported"] and imports["problems"] == []


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker is not running")
def test_the_import_check_runs_in_the_fresh_container_with_the_repositorys_python(tmp_path):
    outcome = solve(tmp_path, UNTESTED_HELPER, sandbox="docker")
    assert outcome.result.status == "failed" and "json.dumpz does not exist" in outcome.result.reason


def test_the_certificate_the_register_and_the_pull_request_report_the_import_check(tmp_path):
    from fastapi.testclient import TestClient

    from issue_to_pr.github.text import pr_body
    from issue_to_pr.viewer.app import create_viewer
    from issue_to_pr.viewer.sheet import short_problem

    outcome = solve(tmp_path, None)
    body = pr_body(number=7, issue_title=ISSUE.title, outcome=outcome, model="scripted", max_attempts=1)
    assert "every changed source file compiles and imports" in body
    page = TestClient(create_viewer(tmp_path / "runs.sqlite3")).get(f"/runs/{outcome.result.run_id}").text
    assert "✓ 1 file compiles and imports, no unknown names" in page
    assert short_problem("pkg/x.py:3: name 'y' is not defined\nChanged code must import, and ...") == "unknown name or import error"
