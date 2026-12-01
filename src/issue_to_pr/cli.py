"""Command line: run the agent on one issue, or serve the web app.

    issue-to-pr serve [--repos PATH ...]          # the UI: start runs, follow them, read the verdict
    issue-to-pr run --repo PATH --issue-file ISSUE.md [--model anthropic:claude-opus-5-5]
    issue-to-pr replay build --out _site          # recorded runs as static pages, no server
    issue-to-pr workflow [--model claude-haiku-5-5] > .github/workflows/issue-to-pr.yml
    issue-to-pr action                            # the GitHub Action's entry point (action.yml runs it)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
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
    elif kind == "setup" and data["name"] == "image":
        print(f"  sandbox: {data['summary']}")


def make_engine(args: argparse.Namespace):
    """The CLI engine the flags ask for, with its billing decided, or None for the API engine."""
    from .engines import CliEngine, EngineConfig

    if args.engine == "api":
        return None
    return CliEngine(EngineConfig(args.engine, binary=args.cli_path, model=args.cli_model or "", billing=args.billing))


def cmd_run(args: argparse.Namespace) -> int:
    from .engines import EngineError
    from .sandbox.local import LocalSandbox

    repo = args.repo.resolve()
    issue = Issue.from_markdown(args.issue_file, number=args.issue_number)
    store = RunStore(args.db)
    budget = Budget(max_usd=args.max_usd, max_seconds=args.max_minutes * 60, max_attempts=args.attempts)
    engine = make_engine(args)
    if engine is not None:
        billing = engine.prepare()
        print(f"Issue #{issue.number}: {issue.title}\nEngine: {engine.spec}\nSandbox: {args.sandbox}")
        if billing.problem:
            print(f"Not started: {billing.problem}.", file=sys.stderr)
            return 2
        print(f"Billing: {billing.sentence}\n")
        sandbox = None
        if args.sandbox == "local":  # scratch copies, verdict replayed in a fresh copy; isolates nothing
            extra = {"test_cmd": args.test_cmd} if args.test_cmd else {}
            sandbox = LocalSandbox(repo=repo, name=repo.name, **extra)
        try:
            outcome = asyncio.run(solve_issue(
                repo=repo, issue=issue, llm=None, engine=engine, store=store, repository=repo.name, budget=budget,
                test_cmd=args.test_cmd or "python -m pytest", install_cmd=args.install_cmd, on_event=_print_event,
                sandbox=sandbox))
        except EngineError as exc:
            print(f"\nStopped: {exc.sentence}.", file=sys.stderr)
            return 1
        finally:
            if sandbox is not None:
                sandbox.remove()
        return _report(outcome.result, args.db, outcome.setup_error)
    llm = make_llm(args.model)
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
        return _report(outcome.result, args.db, outcome.setup_error)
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
    return _report(result, args.db)


def _report(result, db: Path, setup_error: str = "") -> int:
    if setup_error:
        print("Setup failed before the agent started:\n" + setup_error[-1500:])
    if result.usage.cost_usd is not None:
        cost = f"${result.usage.cost_usd:.4f}"
    else:
        cost = "billed to your plan" if result.usage.cost_source == "plan" else "unknown"
    print(f"\nStatus: {result.status}  attempts: {result.attempts}  tool calls: {result.tool_calls}  cost: {cost}  time: {result.duration_s}s")
    if result.reason:
        print(f"Reason: {result.reason}")
    if result.diff:
        print("\n" + result.diff)
    print(f"Run id: {result.run_id} (stored in {db})")
    return 0 if result.status == "resolved" else 1


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .viewer.app import allowed_hosts_for, create_viewer
    from .viewer.service import Settings

    repos = list(args.repos or [])
    repos += [Path(p) for p in os.environ.get("ISSUE_TO_PR_REPOS", "").split(os.pathsep) if p.strip()]
    settings = Settings(install_cmd=args.install_cmd, docker_test_cmd=args.test_cmd or "python -m pytest")
    if args.test_cmd:
        settings.local_test_cmd = args.test_cmd
    try:
        app = create_viewer(args.db, repos=repos, settings=settings, workers=args.max_parallel,
                            allowed_hosts=allowed_hosts_for(args.host))
    except ValueError as exc:
        print(f"issue-to-pr serve: {exc}", file=sys.stderr)
        return 2
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    print(f"issue-to-pr on http://{shown}:{args.port}/  (runs stored in {args.db})")
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("  warning: there is no login. Keep this port off the public internet.", file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_bench_fetch(args: argparse.Namespace) -> int:
    from .bench.tasks import fetch_split, list_splits, save

    splits = args.split or list_splits(args.dataset)
    tasks = [t for split in splits for t in fetch_split(args.dataset, split)]
    save(tasks, args.out)
    print(f"{len(tasks)} tasks from {len(splits)} split(s) -> {args.out}")
    return 0


def cmd_bench_select(args: argparse.Namespace) -> int:
    from .bench.tasks import load, save, select

    chosen = select(load(args.tasks), args.n, created_after=args.created_after, seed=args.seed, per_repo=args.per_repo)
    save(chosen, args.out)
    print(f"{len(chosen)} tasks from {len({t.repo for t in chosen})} repositories -> {args.out}")
    return 0


def cmd_bench_run(args: argparse.Namespace) -> int:
    from .bench.run import run_bench
    from .bench.tasks import load

    budget = Budget(max_usd=args.max_usd, max_seconds=args.max_minutes * 60)
    run_bench(
        load(args.tasks), lambda: make_llm(args.model), args.out, budget=budget, gate=not args.no_gate,
        workdir=args.workdir, effort=args.effort, prune=args.prune,
    )
    return 0


def cmd_bench_grade(args: argparse.Namespace) -> int:
    from .bench.grade import grade

    print(grade(args.run_dir, harness_python=args.harness_python, dataset=args.dataset, split=args.split))
    return 0


def cmd_bench_report(args: argparse.Namespace) -> int:
    from .bench.grade import GradeReport
    from .bench.report import load_records, summarize

    baseline = GradeReport.from_file(args.baseline_grade) if args.baseline_grade else None
    summary = summarize(load_records(args.run_dir), GradeReport.from_file(args.grade), baseline)
    print(summary.markdown)
    (args.run_dir / "summary.json").write_text(json.dumps(summary.rows, indent=2), encoding="utf-8")
    return 0


def cmd_bench_review_sample(args: argparse.Namespace) -> int:
    from .bench.mergeability import make_sample
    from .bench.tasks import load

    key = make_sample(args.predictions, load(args.tasks), args.n, args.out, seed=args.seed)
    print(f"{len(key)} item(s) in {args.out / 'items'}; reviewers fill in {args.out / 'sheet.csv'} "
          f"(verdict: merge, merge-after-changes or reject; minutes spent). Keep {args.out / 'key.json'} from them.")
    return 0


def cmd_bench_review_score(args: argparse.Namespace) -> int:
    from .bench.mergeability import score

    _, table = score(args.review)
    print(table)
    return 0


def cmd_replay_build(args: argparse.Namespace) -> int:
    from .viewer.replay import ReplayError, build_site

    try:
        written = build_site(args.out, data_dir=args.data)
    except ReplayError as exc:
        print(f"issue-to-pr replay: {exc}", file=sys.stderr)
        return 1
    pages = [p for p in written if p.suffix == ".html"]
    size = sum(p.stat().st_size for p in written)
    print(f"{len(pages)} pages, {len(written)} files, {size / 1024:.0f} KB -> {args.out}; every link checked")
    return 0


def cmd_replay_add_run(args: argparse.Namespace) -> int:
    from .viewer.replay import ReplayError, add_run

    try:
        for run_id in args.run:
            print(add_run(RunStore(args.db), run_id, data_dir=args.data))
    except ReplayError as exc:
        print(f"issue-to-pr replay: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_replay_add_grade(args: argparse.Namespace) -> int:
    from .viewer.replay import add_grade

    print(add_grade(args.report, data_dir=args.data))
    return 0


def cmd_action(args: argparse.Namespace) -> int:
    from .github.action import main as action_main

    return action_main()


def cmd_workflow(args: argparse.Namespace) -> int:
    from .github.workflow import WorkflowValues, render

    values = WorkflowValues(label=args.label, model=args.model.removeprefix("anthropic:"), effort=args.effort,
                            max_usd=args.max_usd, test_command=args.test_command, ref=args.ref, engine=args.engine)
    try:
        sys.stdout.write(render(values))
    except ValueError as exc:
        print(f"issue-to-pr workflow: {exc}", file=sys.stderr)
        return 2
    return 0


def add_engine_flags(parser: argparse.ArgumentParser) -> None:
    from .engines import BILLINGS, ENGINES

    parser.add_argument("--engine", choices=ENGINES, default="api",
                        help="api: call the model's API with a key (default). claude-cli / codex-cli: run your own "
                             "installed CLI, headless, with only issue-to-pr's sandboxed tools")
    parser.add_argument("--billing", choices=BILLINGS, default="auto",
                        help="CLI engines: auto bills what the CLI would (an API key in the environment wins, and "
                             "the run says so first); plan takes the key away so the CLI uses its sign-in; api "
                             "needs a key")
    parser.add_argument("--cli-path", default=None, help="CLI engines: the claude or codex binary (default: on PATH)")
    parser.add_argument("--cli-model", default="", help="CLI engines: the model to give the CLI (default: its own)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="issue-to-pr", description="Turn an issue into a tested fix.")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the agent on one issue in a local repository")
    run.add_argument("--repo", type=Path, required=True, help="path to a git repository")
    run.add_argument("--issue-file", type=Path, required=True, help="issue as a file: title on the first line")
    run.add_argument("--issue-number", type=int, default=0)
    run.add_argument("--model", default=default_spec(), help="provider:model, default from LLM_MODEL (engine api)")
    add_engine_flags(run)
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

    for name, text in (("serve", "serve the web app: start runs, follow them live, read the verdict"),
                       ("view", "the same as serve")):
        serve = sub.add_parser(name, help=text)
        serve.add_argument("--db", type=Path, default=DEFAULT_DB, help="the runs database (default runs/runs.sqlite3)")
        serve.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1; there is no login)")
        serve.add_argument("--port", type=int, default=8080)
        serve.add_argument("--repos", type=Path, action="append", metavar="PATH",
                           help="a local git repository the UI may run on; repeat for several")
        serve.add_argument("--max-parallel", type=int, default=1, help="runs at once; later ones queue (default 1)")
        serve.add_argument("--install-cmd", default="pip install --no-cache-dir -e .",
                           help="how --repos repositories are installed in the Docker image")
        serve.add_argument("--test-cmd", default=None,
                           help='how their tests run (default "python -m pytest" in Docker, this Python locally)')
        serve.set_defaults(func=cmd_serve)

    bench = sub.add_parser("bench", help="the benchmark: fetch, select, run, grade, report").add_subparsers(dest="step", required=True)
    fetch = bench.add_parser("fetch", help="download SWE-rebench tasks to a JSON Lines file")
    fetch.add_argument("--dataset", default="nebius/SWE-rebench-leaderboard")
    fetch.add_argument("--split", action="append", help="split to download; repeat for several; default: all")
    fetch.add_argument("--out", type=Path, default=Path("bench/tasks/all.jsonl"))
    fetch.set_defaults(func=cmd_bench_fetch)
    select = bench.add_parser("select", help="draw a fixed sample of tasks")
    select.add_argument("--tasks", type=Path, default=Path("bench/tasks/all.jsonl"))
    select.add_argument("--n", type=int, default=50)
    select.add_argument("--created-after", default="2026-07-01", help="keep tasks created after the model's training cutoff")
    select.add_argument("--per-repo", type=int, default=3)
    select.add_argument("--seed", type=int, default=2026)
    select.add_argument("--out", type=Path, default=Path("bench/tasks/sample.jsonl"))
    select.set_defaults(func=cmd_bench_select)
    brun = bench.add_parser("run", help="run the agent over the sample and write predictions")
    brun.add_argument("--tasks", type=Path, default=Path("bench/tasks/sample.jsonl"))
    brun.add_argument("--out", type=Path, required=True, help="run directory (resumes if it exists)")
    brun.add_argument("--model", default=default_spec())
    brun.add_argument("--effort", default="high")
    brun.add_argument("--no-gate", action="store_true", help="ablation: accept fixes without a reproducing test")
    brun.add_argument("--max-usd", type=float, default=5.0)
    brun.add_argument("--max-minutes", type=float, default=30.0)
    brun.add_argument("--workdir", default="/testbed")
    brun.add_argument("--prune", action="store_true", help="delete each task's images afterwards to save disk")
    brun.set_defaults(func=cmd_bench_run)
    bgrade = bench.add_parser("grade", help="grade predictions with the SWE-rebench harness")
    bgrade.add_argument("--run-dir", type=Path, required=True)
    bgrade.add_argument("--harness-python", required=True, help="python of the environment holding the harness")
    bgrade.add_argument("--dataset", default="nebius/SWE-rebench-leaderboard")
    bgrade.add_argument("--split", default=None)
    bgrade.set_defaults(func=cmd_bench_grade)
    breport = bench.add_parser("report", help="print the results table")
    breport.add_argument("--run-dir", type=Path, required=True)
    breport.add_argument("--grade", type=Path, required=True, help="the harness summary JSON for this run")
    breport.add_argument("--baseline-grade", type=Path, default=None, help="the harness summary JSON for the baseline")
    breport.set_defaults(func=cmd_bench_report)
    rsample = bench.add_parser("review-sample", help="draw a blinded sample of patches for people to judge (mergeability)")
    rsample.add_argument("--predictions", type=Path, action="append", required=True,
                         help="a predictions JSON Lines file (ours or the control's); repeat for each source")
    rsample.add_argument("--tasks", type=Path, default=Path("bench/tasks/sample.jsonl"))
    rsample.add_argument("--n", type=int, default=20, help="patches drawn from each source")
    rsample.add_argument("--seed", type=int, default=2026)
    rsample.add_argument("--out", type=Path, default=Path("bench/review"))
    rsample.set_defaults(func=cmd_bench_review_sample)
    rscore = bench.add_parser("review-score", help="unblind a filled review sheet and print merge rates")
    rscore.add_argument("--review", type=Path, default=Path("bench/review"))
    rscore.set_defaults(func=cmd_bench_review_score)

    replay = sub.add_parser("replay", help="recorded runs as a static site: add runs and grades, then build").add_subparsers(
        dest="step", required=True)
    rbuild = replay.add_parser("build", help="render replay/data as static HTML and check every link")
    rbuild.add_argument("--data", type=Path, default=Path("replay/data"))
    rbuild.add_argument("--out", type=Path, default=Path("_site"))
    rbuild.set_defaults(func=cmd_replay_build)
    radd = replay.add_parser("add-run", help="copy runs out of a run store into replay/data/runs")
    radd.add_argument("--db", type=Path, default=DEFAULT_DB)
    radd.add_argument("--run", action="append", required=True, help="a run id; repeat for several")
    radd.add_argument("--data", type=Path, default=Path("replay/data"))
    radd.set_defaults(func=cmd_replay_add_run)
    rgrade = replay.add_parser("add-grade", help="add the SWE-rebench harness's per-task reports to replay/data")
    rgrade.add_argument("--report", type=Path, action="append", required=True,
                        help="a report.json from the harness's run_evaluation logs; repeat for several")
    rgrade.add_argument("--data", type=Path, default=Path("replay/data"))
    rgrade.set_defaults(func=cmd_replay_add_grade)
    from .github import workflow as wf

    action = sub.add_parser("action", help="the GitHub Action's entry point: run on the labelled issue in $GITHUB_EVENT_PATH")
    action.set_defaults(func=cmd_action)
    flow = sub.add_parser("workflow", help="print the workflow file that runs issue-to-pr as a GitHub Action")
    flow.add_argument("--label", default=wf.DEFAULT_LABEL, help="the label that starts a run")
    flow.add_argument("--model", default=wf.DEFAULT_MODEL, help=" | ".join(wf.MODELS))
    flow.add_argument("--effort", default=wf.DEFAULT_EFFORT, help=" | ".join(wf.EFFORTS))
    flow.add_argument("--max-usd", default=wf.DEFAULT_MAX_USD, help="the cost cap per run, in dollars")
    flow.add_argument("--test-command", default="", help="how the tests run; empty: found from the repository")
    flow.add_argument("--ref", default=wf.DEFAULT_REF, help="the version of the action: a branch, tag or commit")
    flow.add_argument("--engine", default="api", choices=wf.ENGINES,
                      help="api (your Anthropic key), claude-cli (your own Claude Code token) or codex-cli (your OpenAI key)")
    flow.set_defaults(func=cmd_workflow)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
