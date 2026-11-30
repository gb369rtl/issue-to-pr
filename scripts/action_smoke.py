"""One real run of the GitHub Action's entry point on the bundled demo issue, with a real model.

    ANTHROPIC_API_KEY=... uv run python scripts/action_smoke.py [--model claude-haiku-5-5] [--max-usd 0.05]

Everything but the model is local: the remote is a bare repository made from examples/demo-repo,
and GitHub is the tests' fake API over HTTP (tests/fake_github.py), so no repository, issue or pull
request is created anywhere. The model calls go to Anthropic, or to ANTHROPIC_BASE_URL when it is
set. The entry point runs as a separate process with the environment a workflow step gets, exactly
as in tests/test_action_e2e.py, and needs Docker for the sandbox.

It prints the action's log, the comments it posted, the pull request's body and the step outputs.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from action_support import ISSUE, make_remote  # noqa: E402 - after the path is set
from fake_github import FakeGitHub  # noqa: E402
from test_action_e2e import run_action  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--effort", default="high")
    parser.add_argument("--max-usd", default="0.05")
    parser.add_argument("--max-minutes", default="10")
    args = parser.parse_args()
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        print("action_smoke: set ANTHROPIC_API_KEY (or run it through a gate that sets it)", file=sys.stderr)
        return 2
    api_url = os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
    issue = {**ISSUE, "title": "format_duration drops the seconds when there are also minutes or hours",
             "body": (ROOT / "examples" / "demo-repo" / "ISSUE.md").read_text(encoding="utf-8").split("\n", 1)[1].strip()}
    with tempfile.TemporaryDirectory(prefix="itp-smoke-") as tmp:
        tmp_path = Path(tmp)
        remote = make_remote(tmp_path)
        fake = FakeGitHub(issue=issue, clone_url=remote.as_uri())
        with fake.serve() as gh_url:
            ran = run_action(tmp_path, gh_url, api_url, key=key, issue=issue, model=args.model, effort=args.effort,
                             **{"max-usd": args.max_usd, "max-minutes": args.max_minutes})
        print(ran.out.replace(key, "***"))
        print("=== comments ===")
        for body in [c["body"] for c in fake.made("POST", "/issues/7/comments")]:
            print(body.replace(key, "***"), "\n---")
        for pr in fake.made("POST", "/pulls"):
            print("=== pull request ===")
            print(pr["body"].replace(key, "***"))
        print("=== outputs ===", ran.outputs)
        return ran.code


if __name__ == "__main__":
    sys.exit(main())
