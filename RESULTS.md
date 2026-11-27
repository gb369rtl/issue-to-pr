# Results

Only measured numbers go in this file. Anything not yet measured says so, with the reason.

## Where things stand (2026-11-20)

The build is complete and tested, but **none of the agent's own numbers has been measured yet**. Every one of them needs a real model, and no API key has been provided yet. Nothing below is an estimate.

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

None yet. The default for the measured runs is `anthropic:claude-opus-5-5` at effort `high`; the run records name the provider, model and effort for every number.
