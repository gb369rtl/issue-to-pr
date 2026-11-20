"""Command line: run the agent on one issue.

    issue-to-pr run --repo PATH --issue-file ISSUE.md [--model anthropic:claude-opus-5-5]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from .agent.launch import LocalLauncher
from .agent.runner import Budget, run_issue
from .orchestrate import solve_issue
from .issue import Issue
from .llm import default_spec, make_llm
from .store import RunStore

DEFAULT_DB = Path("runs") / "runs.sqlite3"


def _git_head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def _print_event(kind: str, data: dict) -> None:
    if kind == "model":
        cost = data.get("cost_usd")
        cost_text = f"${cost:.4f}" if cost is not None else "cost unknown"
        print(f"  [{data['seq']:>3}] model   {data['summary']}  ({data['input_tokens']} in / {data['output_tokens']} out, {cost_text})")
    elif kind == "tool":
        flag = "!" if data.get("is_error") else " "
        args = json.dumps(data.get("arguments") or {})[:90]
        print(f"  [{data['seq']:>3}] tool {flag} {data['name']} {args}")
    elif kind == "verify":
        print(f"  [{data['seq']:>3}] verify  attempt {data['attempt']}: {data['summary']}")
    elif kind == "control":
        print(f"  [{data['seq']:>3}] {data['name']}")
    elif kind == "baseline":
        failing = ", ".join(data["failing"]) or "none"
        print(f"  baseline: {data['passed']} passing; already failing: {failing}")


def cmd_run(args: argparse.Namespace) -> int:
    repo = args.repo.resolve()
    issue = Issue.from_markdown(args.issue_file, number=args.issue_number)
    llm = make_llm(args.model)
    store = RunStore(args.db)
    budget = Budget(max_usd=args.max_usd, max_seconds=args.max_minutes * 60, max_attempts=args.attempts)
    print(f"Issue #{issue.number}: {issue.title}\nModel: {llm.spec}\nSandbox: {args.sandbox}\n")
    if args.sandbox == "docker":
        outcome = asyncio.run(
            solve_issue(
                repo=repo,
                issue=issue,
                llm=llm,
                store=store,
                repository=repo.name,
                budget=budget,
                test_cmd=args.test_cmd or "python -m pytest",
                install_cmd=args.install_cmd,
                effort=args.effort,
                on_event=_print_event,
            )
        )
        result = outcome.result
        if outcome.setup_error:
            print("Setup failed before the agent started:\n" + outcome.setup_error[-1500:])
    else:
        launcher = LocalLauncher(root=repo, test_cmd=args.test_cmd) if args.test_cmd else LocalLauncher(root=repo)
        result = asyncio.run(
            run_issue(
                issue=issue,
                llm=llm,
                launcher=launcher,
                store=store,
                repository=repo.name,
                base_commit=_git_head(repo),
                budget=budget,
                effort=args.effort,
                on_event=_print_event,
            )
        )
    cost = f"${result.usage.cost_usd:.4f}" if result.usage.cost_usd is not None else "unknown"
    print(f"\nStatus: {result.status}  attempts: {result.attempts}  tool calls: {result.tool_calls}  cost: {cost}  time: {result.duration_s}s")
    if result.reason:
        print(f"Reason: {result.reason}")
    if result.diff:
        print("\n" + result.diff)
    print(f"Run id: {result.run_id} (stored in {args.db})")
    return 0 if result.status == "resolved" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="issue-to-pr", description="Turn an issue into a tested fix.")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the agent on one issue in a local repository")
    run.add_argument("--repo", type=Path, required=True, help="path to a git repository")
    run.add_argument("--issue-file", type=Path, required=True, help="issue as a file: title on the first line")
    run.add_argument("--issue-number", type=int, default=0)
    run.add_argument("--model", default=default_spec(), help="provider:model, default from LLM_MODEL")
    run.add_argument("--effort", default="high", help="low | medium | high | xhigh | max")
    run.add_argument("--test-cmd", default=None, help='how to run pytest, e.g. "python -m pytest"')
    run.add_argument(
        "--sandbox",
        choices=["docker", "local"],
        default="docker",
        help="docker: locked-down container, verdict computed outside it (default). local: no isolation, development only",
    )
    run.add_argument("--install-cmd", default="pip install --no-cache-dir -e .", help="how to install the repository in the image")
    run.add_argument("--attempts", type=int, default=3)
    run.add_argument("--max-usd", type=float, default=5.0)
    run.add_argument("--max-minutes", type=float, default=20.0)
    run.add_argument("--db", type=Path, default=DEFAULT_DB)
    run.set_defaults(func=cmd_run)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
