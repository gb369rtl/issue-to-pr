# Issue to PR

A coding agent that reads a GitHub issue, reproduces it with a failing test, fixes the code in a sandbox, and opens a pull request with its evidence. Every tool is reached over MCP.

The design is in [DESIGN.md](DESIGN.md). This README grows with each build stage.

## Status

| Stage | What | State |
|---|---|---|
| 1 | The three MCP servers (repo, shell, tests), with their own tests | built |
| 2 | The agent loop for one issue, from the command line | built; tested with a scripted model. The run with a real model waits for API keys |

## Try it without a key

The demo repository in `examples/demo-repo` has a seeded bug described in its `ISSUE.md`. A scripted model (`examples/demo-script.json`) replays the steps a good agent takes, against the real MCP servers, so the whole loop runs offline:

```
cp -r examples/demo-repo /tmp/demo && cd /tmp/demo && git init -q && git add -A && git commit -qm init && cd -
uv run issue-to-pr run --repo /tmp/demo --issue-file /tmp/demo/ISSUE.md --model scripted:examples/demo-script.json
```

With a key, pass a real model instead, for example `--model anthropic:claude-opus-5-5` (the default), `openai:<model>`, `gemini:<model>` or `openrouter:<vendor>/<model>`. Keys are read from `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` and `OPENROUTER_API_KEY`.

Every run is stored in `runs/runs.sqlite3`, with each model call and tool call in full.

## Run the tests

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and git.

```
uv sync
uv run pytest
```
