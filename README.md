# Issue to PR

A coding agent that reads a GitHub issue, reproduces it with a failing test, fixes the code in a sandbox, and opens a pull request with its evidence. Every tool is reached over MCP.

The design is in [DESIGN.md](DESIGN.md). This README grows with each build stage.

## Status

| Stage | What | State |
|---|---|---|
| 1 | The three MCP servers (repo, shell, tests), with their own tests | built |

## Run the tests

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and git.

```
uv sync
uv run pytest
```
