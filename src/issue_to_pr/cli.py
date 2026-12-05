"""Command line: run the agent on one issue, or serve the web app.

    issue-to-pr serve [--repos PATH ...]          # the UI: start runs, follow them, read the verdict
    issue-to-pr run --repo PATH --issue-file ISSUE.md [--model anthropic:claude-opus-5-5]
    issue-to-pr run https://github.com/OWNER/REPO/issues/N [--engine claude-cli]   # one GitHub issue, now
    issue-to-pr watch OWNER/REPO [--engine claude-cli]   # run labelled issues one at a time; Ctrl-C stops
    issue-to-pr verify https://github.com/OWNER/REPO/pull/N   # re-run a pull request's recorded verdict
    issue-to-pr verify --repo PATH --branch B --reproducing-test T   # any branch, against issue-to-pr's verdict
    issue-to-pr replay build --out _site          # recorded runs as static pages, no server
    issue-to-pr workflow [--model claude-haiku-5-5] > .github/workflows/issue-to-pr.yml
    issue-to-pr action                            # the GitHub Action's entry point (action.yml runs it)
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .agent.launch import LocalLauncher
from .agent.runner import Budget, run_issue
from .costs import NO_API_COST
from .orchestrate import solve_issue
from .issue import Issue
from .llm import check_endpoint, default_spec, make_llm, parse_spec
from .store import RunStore

DEFAULT_DB = Path("runs") / "runs.sqlite3"


def _git_head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def _print_event(kind: str, data: dict, *, free: bool = False) -> None:
    if kind == "model":
        cost = data.get("cost_usd")
        cost_text = "no API cost" if free else f"${cost:.4f}" if cost is not None else "cost unknown"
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


def _local_inputs(args: argparse.Namespace, model: str) -> dict[str, str]:
    """The Action's inputs, from the command line's flags, for the same checks (github/action.read_inputs)."""
    values = {"ITP_LABEL": args.label, "ITP_MODEL": model, "ITP_ENGINE": args.engine, "ITP_EFFORT": args.effort,
              "ITP_MAX_USD": str(args.max_usd), "ITP_ATTEMPTS": str(args.attempts),
              "ITP_MAX_MINUTES": str(args.max_minutes), "ITP_TEST_COMMAND": args.test_cmd or "",
              "ITP_INSTALL_COMMAND": args.install_cmd or "", "ITP_PYTHON_VERSION": args.python_version or "",
              "ITP_DRAFT": "false" if args.no_draft else "true",
              "ITP_READINESS_MIN_SCORE": str(args.readiness_min_score),
              "ITP_MAX_USD_PER_MONTH": "" if args.max_usd_per_month is None else str(args.max_usd_per_month),
              "ITP_MAX_RUNS_PER_DAY": str(args.max_runs_per_day)}
    return values


def _local_mode(args: argparse.Namespace, model: str):
    """What `watch` and `run <issue URL>` share: the inputs, the credentials, and the engine's billing, said first."""
    from .engines import CliEngine, EngineConfig
    from .github.action import LocalEngine, Secrets, read_inputs, take_secrets
    from .github.watch import github_token

    inputs, problems = read_inputs(_local_inputs(args, model))
    if problems:
        raise SystemExit("issue-to-pr: " + "; ".join(problems))
    snapshot = dict(os.environ)  # the shell's own environment, for the CLI engine's billing rules
    token = github_token(snapshot)
    secrets = take_secrets(os.environ)  # nothing this process starts inherits a key or a token
    secrets = Secrets(secrets.anthropic_key, token)
    local = LocalEngine(billing=args.billing, binary=args.cli_path)
    if inputs.engine != "api":
        engine = CliEngine(EngineConfig(inputs.engine, binary=args.cli_path, model=inputs.cli_model,
                                        billing=args.billing), environ=snapshot)
        billing = engine.prepare()
        if billing.problem:
            raise SystemExit(f"issue-to-pr: not started: {billing.problem}.")
        print(f"Engine: {inputs.engine}. Billing: {billing.sentence}")
    elif not secrets.anthropic_key:
        raise SystemExit("issue-to-pr: the api engine needs ANTHROPIC_API_KEY; or choose --engine claude-cli or "
                         "--engine codex-cli to use your own CLI")
    else:
        print(f"Engine: api, {inputs.model} on your ANTHROPIC_API_KEY, capped at ${inputs.max_usd:.2f} a run.")

    def make_engine(config):
        return CliEngine(config, environ=snapshot)

    api_url = snapshot.get("GITHUB_API_URL") or "https://api.github.com"
    anthropic_url = (snapshot.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
    return inputs, secrets, local, make_engine, api_url, anthropic_url


def cmd_watch(args: argparse.Namespace) -> int:
    from .github.action import ActionRun, Context
    from .ledger import FileLedger
    from .github.watch import Stop, WatchError, WatchOptions, Watcher, check_repository, hostname, state_path

    try:
        repository = check_repository(args.repository)
        inputs, secrets, local, make_engine, api_url, anthropic_url = _local_mode(args, args.model)
        state = args.state or state_path(repository, os.environ)
        work = state.parent / state.stem
        origin = f"`issue-to-pr watch` on {hostname()}"
        stop = Stop(sys.stdout)

        def make_run(event, should_stop):
            ctx = Context(repository=repository, event_name="issues", event=event, api_url=api_url,
                          server_url=args.server_url, run_url="", anthropic_url=anthropic_url,
                          workdir=work / f"issue-{event['issue']['number']}")
            return ActionRun(ctx, inputs, secrets, make_engine=make_engine, should_stop=should_stop, origin=origin,
                             commands=False, local_engine=local, ledger=FileLedger(state.parent / "ledger.json"))

        options = WatchOptions(repository, inputs.label, interval=args.interval, once=args.once, state_file=state,
                               api_url=api_url, server_url=args.server_url)
        watcher = Watcher(options, token=secrets.github_token, make_run=make_run, environ=os.environ,
                          out=sys.stdout, stop=stop)
        return watcher.serve()
    except WatchError as exc:
        print(f"issue-to-pr watch: {exc}.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Quit.", file=sys.stderr)
        return 130


def cmd_run_url(args: argparse.Namespace) -> int:
    from .github.watch import WatchError, parse_issue_url, run_issue_url

    try:
        repository, number, _ = parse_issue_url(args.issue_url)
        model = args.model if args.model.startswith("anthropic:") or ":" not in args.model else "claude-haiku-5-5"
        inputs, secrets, local, make_engine, api_url, anthropic_url = _local_mode(args, model)
        work = Path(tempfile.mkdtemp(prefix="issue-to-pr-run-"))
        print(f"Issue: {args.issue_url}\nWork folder (trajectory, patch): {work}")
        from .github.watch import state_path
        from .ledger import FileLedger

        ledger = FileLedger(state_path(repository, os.environ).parent / "ledger.json")
        result = run_issue_url(args.issue_url, inputs=inputs, secrets=secrets, workdir=work, out=sys.stdout,
                               api_url=api_url, make_run_kwargs={"make_engine": make_engine, "local_engine": local,
                                                                 "ledger": ledger})
    except WatchError as exc:
        print(f"issue-to-pr run: {exc}.", file=sys.stderr)
        return 2
    print(f"\n{result.status.replace('_', ' ')}" + (f": {result.url}" if result.url else
                                                    (f": {result.reason}" if result.reason else "")))
    return 0 if result.status in ("pull_request", "commented", "skipped") else 1


def cmd_verify(args: argparse.Namespace) -> int:
    from .attest import verify_branch, verify_pull_request

    try:
        if args.pull_request:
            from .github.watch import WatchError, github_token

            try:
                token = github_token(os.environ)
            except WatchError:
                token = ""  # a public repository needs none
            report = verify_pull_request(args.pull_request, token=token, sandbox=args.sandbox, out=sys.stdout,
                                         api_url=os.environ.get("GITHUB_API_URL") or "https://api.github.com")
        elif args.repo and args.branch and args.reproducing_test:
            report = verify_branch(args.repo.resolve(), branch=args.branch, base=args.base,
                                   reproducing_test=args.reproducing_test, test_cmd=args.test_cmd or "",
                                   install_cmd=args.install_cmd or "", python=args.python_version or "",
                                   sandbox=args.sandbox)
        else:
            print("issue-to-pr verify: give a pull request's URL, or --repo, --branch and --reproducing-test",
                  file=sys.stderr)
            return 2
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"issue-to-pr verify: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report.to_json(), indent=1) if args.json else report.text())
    ok = report.matches if args.pull_request else report.passed
    return 0 if ok else 1


def cmd_run(args: argparse.Namespace) -> int:
    from .engines import EngineError
    from .sandbox.local import LocalSandbox

    if args.issue_url:
        return cmd_run_url(args)
    if args.repo is None or args.issue_file is None:
        print("issue-to-pr run: give an issue's URL, or --repo and --issue-file", file=sys.stderr)
        return 2
    args.install_cmd = args.install_cmd or "pip install --no-cache-dir -e ."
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
    provider, model_name = parse_spec(args.model)
    if provider == "local":
        # One cheap request to the address in LOCAL_LLM_BASE_URL (default Ollama), before anything is built.
        check = check_endpoint("local", model=model_name)
        if not check.ok:
            print(f"Not started: {check.message}", file=sys.stderr)
            return 2
    llm = make_llm(args.model)
    free = provider == "local"
    on_event = functools.partial(_print_event, free=True) if free else _print_event
    print(f"Issue #{issue.number}: {issue.title}\nModel: {llm.spec}" + (f" ({NO_API_COST})" if free else "")
          + f"\nSandbox: {args.sandbox}\n")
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
                on_event=on_event,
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
                on_event=on_event,
            )
        )
    return _report(result, args.db)


def _report(result, db: Path, setup_error: str = "") -> int:
    if setup_error:
        print("Setup failed before the agent started:\n" + setup_error[-1500:])
    if result.usage.billing == "local":
        cost = NO_API_COST
    elif result.usage.cost_usd is not None:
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
                            max_usd=args.max_usd, test_command=args.test_command, ref=args.ref, engine=args.engine,
                            revise=args.revise or bool(args.ci_workflow), ci_workflow=args.ci_workflow)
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
    run = sub.add_parser("run", help="run the agent on one issue: a GitHub issue's URL, or a local repository and a file")
    run.add_argument("issue_url", nargs="?", default=None,
                     help="a GitHub issue, https://github.com/OWNER/REPO/issues/N: runs it now and opens the pull "
                          "request or comments, as the Action does, with your GitHub token or `gh` sign-in")
    run.add_argument("--repo", type=Path, default=None, help="path to a git repository")
    run.add_argument("--issue-file", type=Path, default=None, help="issue as a file: title on the first line")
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
    run.add_argument("--install-cmd", default=None,
                     help="how to install the repository in the image (default pip install -e .; for an issue URL, "
                          "found from the repository)")
    run.add_argument("--python-version", default="", help="issue URL: the sandbox's Python (default: found)")
    run.add_argument("--label", default="issue-to-pr", help=argparse.SUPPRESS)
    run.add_argument("--no-draft", action="store_true", help="issue URL: open an ordinary pull request, not a draft")
    run.add_argument("--max-usd-per-month", type=float, default=None,
                     help="issue URL: a monthly dollar cap for API billing, across runs on this machine")
    run.add_argument("--max-runs-per-day", type=int, default=10,
                     help="issue URL: on a plan, the most runs a day (UTC) on this machine; 0: no cap")
    run.add_argument("--readiness-min-score", type=int, default=60,
                     help="issue URL: below this agent-readiness score (0-100, no model) it is not run; 0: no check")
    run.add_argument("--server-url", default="https://github.com", help=argparse.SUPPRESS)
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

    watch = sub.add_parser("watch", help="on your own machine: run issues labelled in OWNER/REPO one at a time")
    watch.add_argument("repository", help="OWNER/REPO")
    watch.add_argument("--label", default=wf.DEFAULT_LABEL, help="the label that starts a run")
    watch.add_argument("--model", default=wf.DEFAULT_MODEL, help="engine api and claude-cli: " + " | ".join(wf.MODELS))
    watch.add_argument("--effort", default=wf.DEFAULT_EFFORT, help=" | ".join(wf.EFFORTS))
    watch.add_argument("--max-usd", type=float, default=float(wf.DEFAULT_MAX_USD),
                       help="the cost cap for one run, on an API key")
    watch.add_argument("--attempts", type=int, default=3)
    watch.add_argument("--max-minutes", type=float, default=20.0)
    watch.add_argument("--test-cmd", default="", help="how the tests run (default: found from the repository)")
    watch.add_argument("--install-cmd", default="", help="how the sandbox installs it (default: found)")
    watch.add_argument("--python-version", default="", help="the sandbox's Python (default: found)")
    watch.add_argument("--no-draft", action="store_true", help="open ordinary pull requests, not drafts")
    watch.add_argument("--max-usd-per-month", type=float, default=None,
                       help="a monthly dollar cap for API billing, across every repository watched on this machine")
    watch.add_argument("--max-runs-per-day", type=int, default=10,
                       help="on a plan, the most runs a day (UTC) on this machine; 0: no cap")
    watch.add_argument("--readiness-min-score", type=int, default=60,
                       help="below this agent-readiness score (0-100, no model) an issue is not run but told what is "
                            "missing; 0: no check")
    watch.add_argument("--interval", type=float, default=60.0, help="seconds between polls (default 60)")
    watch.add_argument("--once", action="store_true", help="poll once, run what is labelled, then exit")
    watch.add_argument("--state", type=Path, default=None,
                       help="the state file (default ~/.local/state/issue-to-pr/OWNER__REPO.json)")
    watch.add_argument("--server-url", default="https://github.com", help=argparse.SUPPRESS)
    add_engine_flags(watch)
    watch.set_defaults(func=cmd_watch)

    verify = sub.add_parser("verify", help="re-run a pull request's recorded verdict, or issue-to-pr's verdict on a branch")
    verify.add_argument("pull_request", nargs="?", default=None, help="https://github.com/OWNER/REPO/pull/N")
    verify.add_argument("--repo", type=Path, default=None, help="a local git repository (with --branch)")
    verify.add_argument("--branch", default=None, help="the branch to check against its base")
    verify.add_argument("--base", default="main", help="the base branch (default main)")
    verify.add_argument("--reproducing-test", default=None, help="the test that must fail without the change and pass with it")
    verify.add_argument("--test-cmd", default="", help="how the tests run (default python -m pytest)")
    verify.add_argument("--install-cmd", default="", help="how the sandbox installs the repository")
    verify.add_argument("--python-version", default="", help="the sandbox's Python (default 3.14)")
    verify.add_argument("--sandbox", choices=["docker", "local"], default="docker",
                        help="docker (default): a fresh locked-down container; local: no isolation, development only")
    verify.add_argument("--json", action="store_true", help="print the report as JSON")
    verify.set_defaults(func=cmd_verify)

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
    flow.add_argument("--revise", action="store_true",
                      help="also start on /agent go and /agent revise from maintainers, and on reviews requesting changes")
    flow.add_argument("--ci-workflow", default="",
                      help="with --revise: your CI workflow's name, to retry once when it fails on issue-to-pr's pull request")
    flow.set_defaults(func=cmd_workflow)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
