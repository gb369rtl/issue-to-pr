"""One real run of the GitHub Action's entry point on the bundled demo issue, with a real model.

    ANTHROPIC_API_KEY=... uv run python scripts/action_smoke.py [--model claude-haiku-5-5] [--max-usd 0.05]

Everything but the model is local: the remote is a bare repository made from examples/demo-repo,
and GitHub is the tests' fake API over HTTP (tests/fake_github.py), so no repository, issue or pull
request is created anywhere. The model calls go to Anthropic, or to ANTHROPIC_BASE_URL when it is
set. The entry point runs as a separate process with the environment a workflow step gets, exactly
as in tests/test_action_e2e.py, and needs Docker for the sandbox.

It prints the action's log, the comments it posted, the pull request's body and the step outputs.
With --keep DIR it also copies the run's artifact there (the trajectory, the patch and the summary,
as the action uploads them, already redacted), with the log, comments and outputs beside them.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from action_support import ISSUE, make_remote
from fake_github import FakeGitHub
from test_action_e2e import run_action


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--effort", default="high")
    parser.add_argument("--max-usd", default="0.05")
    parser.add_argument("--max-minutes", default="10")
    parser.add_argument("--keep", type=Path, default=None, help="copy the run's artifact and texts to this folder")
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
        if args.keep is not None:
            args.keep.mkdir(parents=True, exist_ok=True)
            artifact = ran.runner_temp / "issue-to-pr" / "artifact"
            for item in artifact.iterdir() if artifact.is_dir() else []:
                shutil.copyfile(item, args.keep / item.name)
            texts = {"log.txt": ran.out, "comments.json": json.dumps([c["body"] for c in fake.made("POST", "/issues/7/comments")], indent=1),
                     "outputs.json": json.dumps(ran.outputs, indent=1)}
            for name, text in texts.items():
                (args.keep / name).write_text(text.replace(key, "***") + "\n", encoding="utf-8")
            print(f"kept in {args.keep}")
        return ran.code


if __name__ == "__main__":
    sys.exit(main())
