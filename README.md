# Issue to PR

A coding agent that takes a GitHub issue and returns a draft pull request with its evidence, or a comment saying why it could not. It reproduces the issue with a failing test, fixes the code inside a locked-down container, and only opens a pull request when the runner itself has checked the fix in a fresh container: the new test fails without the change, passes with it, and the rest of the suite is no worse than before. Every tool the agent uses is reached over MCP. A person reviews and merges.

The design this was built from is in [DESIGN.md](DESIGN.md). Where the build departs from it, the reason is under [Departures from the design](#departures-from-the-design). Measured numbers are in [RESULTS.md](RESULTS.md).

## How a run works

1. **Trigger.** The `agent:fix` label on an issue, or a `/agent fix` comment from someone with write access. The webhook checks GitHub's signature, answers at once, and queues the work.
2. **Sandbox.** The runner clones the repository and builds an image: the code as a single fresh commit (no history, so no later fix to look up), its dependencies installed while the network is on. Each run then starts a container with no network, an unprivileged user, every capability dropped, a read-only root filesystem, and limits on CPU, memory and processes.
3. **Baseline.** The suite runs once before the agent starts. Tests that already fail are recorded and left out of the verdict.
4. **Agent.** The model sees the issue as data, and three MCP servers that run inside the container: `repo` (search, read, list, patch, diff), `shell` (one command at a time) and `tests` (list and run, with structured results). It locates the code, writes a test that fails for the reason in the issue, fixes the code, and calls `submit`.
5. **Verdict, outside the sandbox.** The runner takes the patch out and checks it against fixed rules (no CI, lock-file, test-config or dependency changes; no deleted, skipped or weakened tests; at most 300 changed lines). It then replays the patch in a fresh container: with only the test part applied, the reproducing test must fail on an assertion or the reported exception, not an import or syntax error; with the whole patch it must pass, and the suite must have no new failures. A failed check goes back to the agent as the result of its `submit` call. There are three attempts.
6. **Pull request or comment.** A verified patch is committed by the bot with a message the runner writes, pushed to `agent/issue-N`, and opened as a draft whose body is a change notice: reason, reproduced by, change, verified by, limits used. Anything the model wrote appears only as plain text in a code block. Otherwise the issue gets a comment saying what was tried and where it stopped. Either way the label is removed.

Only the patch ever leaves the container, and the GitHub token never enters it.

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- git
- Docker (Docker Desktop on Windows and macOS). The first image build downloads a few hundred megabytes; later builds reuse the cached layers.
- For a real run, a key for one model provider (below). Nothing else needs a key.

```
uv sync
```

## Try it without a key

`examples/demo-repo` is a small package with a seeded bug, described in its `ISSUE.md`. `examples/demo-script.json` is a scripted model that replays the steps a good agent takes. The MCP servers, the sandbox and the verdict are all real.

```
cp -r examples/demo-repo /tmp/demo && (cd /tmp/demo && git init -q && git add -A && git commit -qm init)
uv run issue-to-pr run --repo /tmp/demo --issue-file /tmp/demo/ISSUE.md --issue-number 7 \
    --model scripted:examples/demo-script.json
uv run issue-to-pr view        # then open http://127.0.0.1:8080/
```

`--sandbox local` skips Docker and runs the servers as plain subprocesses. That is for development only: it isolates nothing.

## Run it with a model

Pass `--model provider:model`, or set `LLM_MODEL`. Keys are read only from the environment.

| Provider | Example | Key |
|---|---|---|
| Anthropic (default) | `anthropic:claude-opus-5-5` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai:<model id>` | `OPENAI_API_KEY` |
| Google Gemini | `gemini:<model id>` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |
| OpenRouter | `openrouter:<vendor>/<model id>` | `OPENROUTER_API_KEY` |

```
uv run issue-to-pr run --repo path/to/repo --issue-file issue.md --model anthropic:claude-opus-5-5 \
    --max-usd 5 --max-minutes 20 --attempts 3
```

`--install-cmd` sets how the repository is installed in the image (default `pip install -e .`), and `--test-cmd` how its tests run (default `python -m pytest`). Costs come from `src/issue_to_pr/llm/prices.json`; a model missing from it reports its cost as unknown rather than a guess, and OpenRouter's own per-call cost is used when it is returned.

## The GitHub App

1. Create a GitHub App with these repository permissions: **Contents** read and write, **Issues** read and write, **Pull requests** read and write, **Metadata** read. Do not grant **Workflows**: without it, nothing the agent pushes can add or change CI. Subscribe to the **Issues** and **Issue comment** events, and set a webhook secret.
2. Install it on the repositories it may work on, and create an `agent:fix` label there.
3. Run the webhook where GitHub can reach it:

```
export GITHUB_APP_ID=...  GITHUB_APP_PRIVATE_KEY_PATH=path/to/key.pem  GITHUB_WEBHOOK_SECRET=...
export ANTHROPIC_API_KEY=...          # or another provider's key, with LLM_MODEL
uv run uvicorn issue_to_pr.github.webhook:app --port 8000
```

Each run gets an installation token limited to that one repository and to the permissions above, valid for an hour. Pull requests open as drafts. Also set the repository to require approval before workflows run on pull requests, so CI that holds secrets waits for a person.

## The benchmark

Resolve rates are measured on fresh tasks from [SWE-rebench](https://swe-rebench.com/), which collects new real-world issues every month, and graded by its own Docker harness with tests the agent never sees.

```
uv run issue-to-pr bench fetch --out bench/tasks/all.jsonl
uv run issue-to-pr bench select --tasks bench/tasks/all.jsonl --n 50 --created-after 2026-07-01 --out bench/tasks/sample.jsonl
uv run issue-to-pr bench run --tasks bench/tasks/sample.jsonl --out bench/runs/opus --model anthropic:claude-opus-5-5 --prune
uv run issue-to-pr bench run --tasks bench/tasks/sample.jsonl --out bench/runs/opus-nogate --no-gate --prune

uv venv .harness && uv pip install --python .harness git+https://github.com/SWE-rebench/SWE-bench-fork
uv run issue-to-pr bench grade --run-dir bench/runs/opus --harness-python .harness/bin/python
uv run issue-to-pr bench report --run-dir bench/runs/opus --grade bench/runs/opus/<report>.json --baseline-grade <mini-swe-agent report>.json
```

- Only patches the runner verified are submitted, so the benchmark credits exactly what would have become a pull request.
- The agent sees the task's pytest options but never its test paths, which point at the hidden tests.
- `--prune` deletes each task's images afterwards; task images are large and a 50-task run will not fit on a small disk otherwise.
- The control is [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) run on the same tasks with the same model and dollar budget, graded the same way. `bench report --baseline-grade` prints the paired 2×2 table and an exact McNemar test.

## Tests

```
uv run pytest                    # everything; Docker tests skip if Docker is not running
uv run pytest -m "not docker"    # the fast offline part
```

The Docker tests prove the sandbox: the container settings, a scripted fix with the network off, a model obeying a hostile issue (DNS, outbound connections, the Docker host, system writes, sudo, git history and host secrets all out of reach), and the outside verdict refusing a test that already passes, an import error posing as a reproduction, and a `conftest.py` written to hide a failure. The GitHub flow runs end to end against a fake API and a local bare repository.

## Layout

```
src/issue_to_pr/
  mcp_servers/   repo, shell and tests servers (MCP SDK v2), and the pytest result plugin
  agent/         the loop, the system prompt, the runner's submit/give_up tools, server launchers
  sandbox/       image build (repository snapshot or benchmark task image) and the locked-down container
  rules.py       the diff rules
  verdict.py     the verdict computed in a fresh container
  orchestrate.py one issue end to end
  github/        App authentication, REST calls, webhook, worker, PR and comment text
  bench/         task fetching and sampling, runs, grading, statistics, report
  viewer/        the run viewer
  llm/           one interface over Anthropic, OpenAI, Gemini and OpenRouter (vendored)
```

## Departures from the design

The design was reviewed against the state of the field in November 2026 before the build. These are the changes that came out of that review, and of building.

| Design | Build | Why |
|---|---|---|
| Headline score on 50 SWE-bench Verified tasks | 50 SWE-rebench tasks created after the model's training cutoff | OpenAI stopped reporting Verified in February 2026 over contaminated and flawed tests, and stronger tests reject about one in five of its "resolved" patches. Fresh tasks cannot have been memorised. |
| No control | mini-SWE-agent on the same tasks, model and budget, with a paired test | A resolve rate means little without a reference scaffold run the same way. |
| 20 self-seeded issues in the resolve rate | Moved to an end-to-end test of the GitHub path | Bugs seeded by the builder are a weak measure of the agent. |
| Tests judged in the agent's sandbox | Verdict computed outside, in a fresh container from the clean image | The agent's shell can edit anything in its own container, including test configuration and the tests server. |
| Diff rules on CI, lock files, tests and size | Also test configuration (`conftest.py`, `pytest.ini`, `tox.ini`, pytest and coverage sections) | Editing test configuration is the easiest way to fake a green suite. |
| "Make a test fail" | It must fail on an assertion or the reported exception | An import or syntax error proves nothing about the bug. |
| 40 tool calls per run | Dollars and wall time as the main caps; 120 tool calls per attempt | Current agents use 100 to 350 steps; 40 would make "out of budget" the main failure. |
| Network off, non-root, limits | Also: all capabilities dropped, no-new-privileges, read-only root, no swap, and history replaced by one snapshot commit | Each closes a documented escape or shortcut. |
| Every tool over MCP | The sandbox tools are MCP; `submit` and `give_up` are the runner's own | They are signals to the runner, not actions in the sandbox, and the runner decides the outcome. |
| Tools declare read-only | Declared as MCP annotations, enforced by the runner | The MCP spec says clients must treat annotations as untrusted hints. |
| Pull request | Draft pull request; no Workflows permission; comment trigger needs write access; issue text stripped of hidden content; model text shown only as plain text | An agent's code reaches CI with secrets once a PR opens, and its own words can carry an injected payload. |
| One model | Anthropic, OpenAI, Gemini and OpenRouter behind one interface | Requested for this build; results name the provider and model. |
| Success includes "PRs merged without changes" | Dropped | On the author's own repositories it would be self-graded. |
| Run store keeps a result summary per step | Full arguments, results, tokens and cost per step, exportable as JSON Lines | A trajectory a reviewer can audit. |
| — | A run viewer, drawn as an engineering change sheet | The evidence should be the first thing a reviewer sees. |

## Status

| Stage | What | State |
|---|---|---|
| 1 | The three MCP servers, with their own tests | done |
| 2 | The loop for one issue, from the command line | done; tested with a scripted model |
| 3 | The sandbox: image, network off, limits | done; a hostile issue reaches nothing |
| 4 | Baseline, reproduce-first and the diff rules | done; a run with no failing test opens no pull request |
| 5 | The GitHub App | done against a fake GitHub; the live check needs a test repository |
| 6 | Scoring | harness done; the measured run needs API keys |
| 7 | The run viewer | done |

What is left needs keys or approval: the real-model runs, the benchmark and its control, and the live GitHub check. [RESULTS.md](RESULTS.md) says exactly what has and has not been measured.
