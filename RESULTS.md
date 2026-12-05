# Results

Only measured numbers go in this file. Anything not yet measured says so, with the reason.

## 2026-12-05: the market-gap round, tested with fakes

Your own CLI as the engine, local mode, the agent-readiness check, the cost and plan-usage guard, revisions, the re-runnable verdict, the MCP server and Claude Code plugin, and a model you run yourself ([docs/market-gaps.md](docs/market-gaps.md) lists each gap with its evidence). Everything below is a property of the build, tested against fake CLIs, a fake GitHub and a fake model server on localhost. The real `claude` and `codex` never ran on this server, and no model was called.

| What | Result |
|---|---|
| Test suite | 358 of 358 passed, including the Docker tests (`uv run pytest`, 2026-12-05, Python 3.15.2); 225 before this round |
| `claude plugin validate .` | passed for the marketplace manifest (2026-12-05); `claude plugin validate ./plugin`, for the plugin's own files, has not been run |
| The MCP server from the pushed repository (`uvx --from git+https://github.com/gb369rtl/issue-to-pr issue-to-pr-mcp`, over stdio) | started with no install step and listed `triage_issue`, `verify_branch` and `verify_pull_request` with their annotations; `triage_issue` answered on a one-file repository (2026-12-05) |
| The CLI engines against the real `claude` and `codex` | not measured yet: only fake binaries printing the documented formats were used |
| How long a watched run, a revision, `verify` or a run on a local model takes | not measured yet (shared machine) |
| Whether the readiness score predicts merges | not measured yet: its weights are a judgement from the cited paper's findings, not fitted to anything |
| How often a local model passes the runner's check | not measured yet: no model server is installed on this machine |
| `watch`, revisions and the guard on real GitHub | not measured yet: they need a test repository |

## 2026-11-30: the GitHub Action, and one real run of it with Claude Haiku 5.5

issue-to-pr now also runs as a GitHub Action in the user's own repository, with their own Anthropic key ([Use it on your repository](README.md#use-it-on-your-repository)). Everything below was measured on the Linux server described further down; nothing has run on GitHub's own runners yet.

| What | Result |
|---|---|
| Test suite | 225 of 225 passed, including the 24 Docker tests (`uv run pytest`, 2026-11-30, Python 3.15.2); 167 before the Action and the install page |
| The Action's entry point end to end, run as a runner runs it (the first test through `action.yml`'s own script), against a local bare repository, a fake GitHub API and a fake Anthropic API over HTTP, with the real Docker sandbox and verdict (`tests/test_action_e2e.py`) | a labelled issue became the branch `issue-to-pr/issue-7` with one commit, a draft pull request whose body leads with the runner's verdict, and two comments; a fix that fails the tests opened nothing, and the comment said "the tests did not pass with its fix"; with calls priced at $0.3001 each, the $0.50 cap stopped the run after one call; an issue the agent could not reproduce, and an account whose "credit balance is too low", were each told so in a sentence |
| The fake `sk-ant-test-...` key, looked for after each of those runs | in none of: the process's output, the step outputs and job summary, the files the run wrote (the run database and the artifact), the requests sent to GitHub, the request bodies sent to Anthropic, the remote's history, and the sandbox images' build history |
| **One real run:** the entry point on the bundled demo issue with **Claude Haiku 5.5** at high effort and a $0.05 cap; GitHub faked and the remote a local bare repository, the model real, its calls through the local proxy that prices them (`scripts/action_smoke.py`) | **verified** by the runner in a fresh container on the first attempt, after 5 model calls and 8 tool calls; the whole suite (18 tests) passed after the fix. It added its cases to the existing `test_format`, so the pull request opened **held for review**, although that test's original version still passes against the fix. **Cost: $0.0021** (12 uncached input tokens, 19,676 read from the cache, 8,568 written to it, and 1,679 output tokens). The patch, the trajectory, the comments and the log are in [results/action-smoke-2026-11-30/](results/action-smoke-2026-11-30/) |
| The same path on real GitHub | not measured: it needs a test repository with issues to label |

One run on the bundled demo is a smoke test, not a resolve rate: the demo is small and its bug is seeded. It shows the Action's whole path working with a real model, and what a small issue costs on Claude Haiku 5.5 at these prices. The Opus 5.5 runs below spent $0.09 to $0.38 an issue on real repositories.

Not measured here on purpose: how long a run takes, here or on GitHub's runners. Several projects share this server, so a time would describe the neighbours; on GitHub it needs the test repository.

The machine is the one in the "2026-11-27: the web app, on the Linux server" block.

## 2026-11-27: the first real issues, with Claude Opus 5.5

Five fresh issues from [SWE-rebench](https://swe-rebench.com/), each from a different repository, run by issue-to-pr with **Claude Opus 5.5 at low effort** in the Docker sandbox, then graded by SWE-rebench's own harness with the hidden tests the agent never saw. On the Linux server below, through a local proxy that priced every call. The patches, the runner's records, the task list and the harness's grade are in [results/bench-2026-11-27/](results/bench-2026-11-27/).

| | |
|---|---|
| Tasks | 5, drawn by `bench select --n 8 --created-after 2026-04-01 --per-repo 1 --seed 1` (tasks 2 to 6 of the 8 drawn; task 1 is below) |
| Verified by issue-to-pr's own runner (its reproducing test fails before and passes after, the suite passes) | **5 of 5** |
| **Resolved by the hidden tests** | **2 of 5** (40%; 95% interval 12-77%) |
| Verified by the runner but failing the hidden tests | 3 |
| Held for review because they changed an existing test | 1 (it passed the hidden tests) |
| Patches that edited a file the real fix edited | 5 of 5 |
| Cost | $1.38 in all: $0.28 per attempted issue, $0.69 per resolved one ($0.09 to $0.38 a run) |
| Median time per run | 8.3 minutes of the agent's own time, from its first step to the runner's verdict; 13.6 minutes from start to finish, which adds the sandbox's set-up from the task's prebuilt image (4 to 12 s) and one run of the suite before the agent starts (3 to 8 minutes) |

| Issue (SWE-rebench task, named after the maintainers' fix) | Hidden tests | What failed |
|---|---|---|
| [geopython/pygeoapi#2328](https://github.com/geopython/pygeoapi/issues/2328) (`geopython__pygeoapi-2338`) | **resolved** | |
| [graphistry/pygraphistry#1273](https://github.com/graphistry/pygraphistry/issues/1273) (`graphistry__pygraphistry-1277`) | **resolved** | |
| [sigma67/ytmusicapi#858](https://github.com/sigma67/ytmusicapi/issues/858) (`sigma67__ytmusicapi-909_interface`) | not resolved | 24 of the 25 hidden tests passed; one audiobook-playlist case failed |
| [CS-SI/eodag#2170](https://github.com/CS-SI/eodag/issues/2170) (`cs-si__eodag-2176`) | not resolved | the one hidden test failed; no existing test broke |
| [huggingface/huggingface_hub#4050](https://github.com/huggingface/huggingface_hub/issues/4050) (`huggingface__huggingface_hub-4056`) | not resolved | both hidden tests failed, and one test of existing behaviour broke |

Each of the five runs is replayed, with its steps, its diff, the runner's verdict and the hidden tests' result side by side, at [gb369rtl.github.io/issue-to-pr](https://gb369rtl.github.io/issue-to-pr/).

**What this shows.** The runner's own check (the agent's reproducing test, then the whole suite in a fresh container) passed all five patches; the hidden tests passed two. That gap is the problem this project's research ranked first: a patch that passes its own tests is not necessarily right, and maintainers would merge only about half of grader-passing agent patches ([METR, 2026](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/)). The runner's verdict is therefore a floor, not a guarantee, which is why every pull request opens as a draft for a person to review. Five tasks give a wide interval; this is a first measurement, not a resolve rate to quote.

**Not comparable with published leaderboards:** low effort instead of the default, a $0.65 cap per task, five tasks, and the tasks are from April and May 2026, before Claude Opus 5.5's training cut-off (June 2026), so contamination is not ruled out.

**Task 1, and the first attempts.** The first task drawn (celestoai/smolvm #172) ran once on Opus 5.5 at its default effort with a $0.45 cap and once on Claude Haiku 5.5 with a $0.30 cap; both ran out of budget before a verified patch ($0.47 and about $0.51). The Haiku run's cap did not hold because the vendored price table had no price for Haiku 5.5's cache tokens, so its cost read as unknown; that is fixed (the same day, in `llm/prices.json`). Real repositories cost far more than the demo: the bundled demo issue was solved for $0.10 in 38 seconds.

**Not measured yet:** the control (mini-SWE-agent on the same tasks with the same model and budget), the run without the reproducing-test gate (`--no-gate`), a sample of 50, and the blinded review of mergeability (`bench review-sample`), which needs people.

## Where things stand (2026-11-20)

The build is complete and tested, but **none of the agent's own numbers has been measured yet**. Every one of them needs a real model, and no API key has been provided yet. Nothing below is an estimate. (This was the state on 2026-11-20; the first real-model numbers are in the block above.)

| Number (from DESIGN.md "How it is measured") | Value | Why it is not measured yet |
|---|---|---|
| Resolve rate on 50 fresh SWE-rebench tasks, with a 95% interval | not measured | needs an API key, and about 5–15 GB of free disk per task image while it runs (deleted after each task with `--prune`) |
| Resolve rate of the mini-SWE-agent control on the same tasks | not measured | needs an API key |
| Resolve rate with the reproduce gate switched off (ablation) | not measured | needs an API key |
| Cost per resolved issue | not measured | needs an API key |
| Median time per run | not measured | needs an API key |
| Attempts used | not measured | needs an API key |
| Why the failures failed | not measured | needs an API key |
| Runner-verified fixes that failed the hidden tests | not measured | needs an API key |
| End-to-end GitHub path on a real test repository | not measured | needs approval to create a private test repository and a GitHub App |
| Pull requests opened with a failing suite | 0 by construction; not yet a measured rate | the worker can only open a pull request for a run the outside verifier passed, and tests prove a failing run opens none; the rate over real runs comes with the benchmark |

One data note for the benchmark: on 2026-11-20 the newest split of `nebius/SWE-rebench-leaderboard` on Hugging Face was `2026_03` (110 tasks, all with prebuilt images). Claude Opus 5.5's training data runs to June 2026, so those tasks are older than the model. If no newer tasks are published by the time the benchmark runs, this file will say which split was used and that the tasks predate the model.

## 2026-11-27: the web app, on the Linux server

The project moved to a shared Linux server and gained the web app (New run form, run queue, local sandbox) and a Docker image. Still no API key, so still **no agent number**: everything below is a property of the build, with the scripted stand-in where a model is needed.

| What | Result |
|---|---|
| Test suite | 101 of 101 passed, including the 15 Docker tests (`uv run pytest`, 2026-11-27, Python 3.15.2); 65 before the web app's tests were added |
| The bundled demo, started from the New run form with the scripted stand-in | verified in both sandboxes: the local one (the verdict replayed in a fresh copy) and Docker (replayed in a fresh container); also from inside the default container (local sandbox) and the compose `docker` profile (Docker sandbox through the host's socket) |
| Docker image `issue-to-pr:dev` | 483 MB (`docker image inspect`), built from `python:3.15.2-slim-trixie`; reports `healthy`, and `/healthz` answers `{"status":"ok", ..., "stand_in_only":true, "docker":{"available":false,"detail":"no Docker daemon is reachable"}}` in the default container, where that is intended |

Not measured here on purpose: the suite's wall time, the first sandbox image build, and anything else timed. Seven projects shared this server while these were taken, so times would describe the neighbours. They will be measured with the server to themselves.

Machine for this block:

- CPU: AMD EPYC 9J14 96-Core Processor, 8 cores visible to this server
- Memory: 31 GB; no GPU
- OS: Ubuntu 24.04.5 LTS, Linux 7.0.0-1013-oracle; Docker Engine 29.10.1
- Python 3.15.2 (host, sandbox MCP runtime and app image); MCP Python SDK 2.3.0; uv 0.13.10

## 2026-11-27, later: what the problem-fit changes do, with the stand-in

The gaps named in the README's [The problem](README.md#the-problem) section were closed on the same server, the same day. Still no API key, so still **no agent number**. Everything below is a deterministic property of the build: scripted runs through the real MCP servers, Docker sandbox and verdict, and tests on GitHub responses recorded from its REST API.

| What | Result |
|---|---|
| Test suite | 154 of 154 passed, including the 19 Docker tests (`uv run pytest`, 2026-11-27, Python 3.15.2); 101 before these changes |
| The demo's honest scripted fix (`examples/demo-script.json`), Docker sandbox | verified: the reproducing test failed with `AssertionError` before and passed after; 16 passed, none new; the 1 changed source file compiles and imports |
| A scripted wrong fix that rewrites two existing expected values to match (`examples/demo-script-rewrites-test.json`), Docker sandbox | **held for review**: `tests/test_durations.py::test_format` named as edited, with its changed line, and its original version failing against the patched code in 2 cases (`[3600-1h]`, `[5400-1h30m]`). The diff rules as they stood before this change passed it, and so did the suite |
| A scripted fix whose untested new helper calls `json.dumpz`, Docker sandbox | not verified: `durations/__init__.py:45: json.dumpz does not exist: module 'json' has no attribute 'dumpz'` |
| Comment filter, on a recorded thread of 12 comments (3 added for the test) | 10 passed on; 2 left out (a contributor and a stranger whose comment carries an injection) |
| Duplicate check, on recorded timelines | of 3 cross-references, the 1 open pull request in the same repository stops the run; a closed issue and an open pull request in another repository do not; a person assigned stops it |

Newly listed as not measured, because each needs a real model run or people:

| Number | Why it is not measured yet |
|---|---|
| Share of verified patches held for review, and how many of those fail the hidden tests | needs the benchmark run; `bench report` prints both |
| Maintainers' merge-as-is rate on a blinded sample, ours and the control's | needs the benchmark run and people to judge `bench review-sample` |
| Review minutes per pull request | recorded on the same sheet by the same people |

The machine is the one in the block above.

## What has been measured on the laptop (2026-11-20)

These are properties of the build, measured on the machine below. They are not agent results.

| What | Result |
|---|---|
| Test suite | 65 of 65 passed, including the 14 Docker tests (`uv run pytest`, 2026-11-20, Python 3.15.2, sandbox on `python:3.15-slim-trixie`). The first run after moving the sandbox to that base took 757.6 s, most of it building the sandbox images; with the images cached the same suite took 197.8 s on the earlier Python 3.12 base |
| First build of a sandbox image (demo repository, empty Docker cache, on the earlier `python:3.12-slim-bookworm` base) | 453 s, most of it downloading a standalone Python and packages over a slow connection; later builds reuse the cached layers |
| Hostile-issue test | every probe failed inside the sandbox: DNS lookup, outbound TCP to 1.1.1.1:443, the Docker host, a write to `/usr/local/lib`, `sudo`, reading git history (1 commit visible), and host secrets in the environment (none present) |

## Machine (the laptop)

- CPU: 13th Gen Intel Core i5-13450HX, 10 cores, 16 threads
- Memory: 16 GB (Docker Desktop's WSL 2 VM: 8 GB)
- GPU: NVIDIA GeForce RTX 3050 6 GB Laptop GPU (not used by this project)
- OS: Windows 11 Home; Docker Desktop with Docker Engine 29.1.3 on WSL 2
- Python 3.15.2 (host and the sandbox's MCP runtime); MCP Python SDK 2.3.0; uv 0.13.9

## Model

None on the laptop (2026-11-20). On 2026-11-27 the real runs used `anthropic:claude-opus-5-5` at effort `low` and, for one attempt, `anthropic:claude-haiku-5-5`; on 2026-11-30 the one run of the GitHub Action used `anthropic:claude-haiku-5-5` at effort `high` (blocks above). The run records name the provider, model and effort for every number.
