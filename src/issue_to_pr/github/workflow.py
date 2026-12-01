"""The workflow file a repository adds to run issue-to-pr as a GitHub Action, and the rules for its values.

    issue-to-pr workflow --label issue-to-pr --model claude-haiku-5-5 --max-usd 0.50 > .github/workflows/issue-to-pr.yml

The install page's form fills the same template in the browser (viewer/static/install.js).
Both escape the values the same way and accept the same values; a test runs the two on the
same inputs and compares the files, so they cannot drift apart.

Every value is either chosen from a list (model, effort), checked against a pattern that
leaves no way out of its place in the YAML (label, cap), or written as a single-quoted YAML
string (test command). Nothing a person types can add a key, a step or a permission.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..llm.prices import price_for

ACTION = "gb369rtl/issue-to-pr"
DEFAULT_REF = "main"
DEFAULT_LABEL = "issue-to-pr"
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_EFFORT = "high"
DEFAULT_MAX_USD = "0.50"
MODELS = {
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-opus-5-5": "Claude Opus 5.5",
}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# The workflow's GITHUB_TOKEN gets these and nothing else (every scope not named is "none").
PERMISSIONS = {"contents": "write", "pull-requests": "write", "issues": "write"}
SECRET = "ANTHROPIC_API_KEY"

# Letters, digits, space and . _ / : - ; starting and ending with a letter, digit or one of ._/-.
# No quote, no "#", and no ": ", so the label is safe inside the `if:` expression and as a YAML scalar.
LABEL_PATTERN = r"^[A-Za-z0-9](?:[A-Za-z0-9._/ :-]{0,48}[A-Za-z0-9._/-])?$"
# Dollars with at most two decimals, from 0.01 to 50.
MAX_USD_PATTERN = r"^\d{1,2}(?:\.\d{1,2})?$"
MAX_USD_RANGE = (0.01, 50.0)
TEST_COMMAND_MAX = 300

TEMPLATE = """\
# issue-to-pr: add the label "__LABEL_RAW__" to an issue, and a coding agent
# reproduces it with a failing test, fixes it in a sandbox with no network,
# runs your tests and opens a draft pull request with the verdict, or
# comments on the issue saying why it stopped. It runs on this repository's
# runner with your own Anthropic key. https://gb369rtl.github.io/issue-to-pr/
name: issue-to-pr

on:
  issues:
    types: [labeled]

# Only what a run needs: push its branch, open the pull request, comment.
permissions:
  contents: write
  pull-requests: write
  issues: write

# One run per issue at a time.
concurrency:
  group: issue-to-pr-${{ github.event.issue.number }}
  cancel-in-progress: false

jobs:
  fix:
    if: github.event.label.name == '__LABEL_RAW__'
    runs-on: ubuntu-latest
    timeout-minutes: 60
    steps:
      - uses: gb369rtl/issue-to-pr@__REF__
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          label: __LABEL__
          model: __MODEL__
          effort: __EFFORT__
          max-usd: __MAX_USD__
          # Empty: python -m pytest, when the repository has pytest tests.
          test-command: __TEST_COMMAND__
"""


ENGINES = ("api", "claude-cli", "codex-cli")
# What replaces the key line for each CLI engine: the engine, and the user's own credential from their own secret.
ENGINE_LINES = {
    "claude-cli": [
        "engine: claude-cli",
        "# Your OWN token: run `claude setup-token` on your machine and store it",
        "# as the repository secret CLAUDE_CODE_OAUTH_TOKEN. Runs use your Claude plan.",
        "claude_code_oauth_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}",
    ],
    "codex-cli": [
        "engine: codex-cli",
        "# In CI Codex needs an API key: OpenAI says not to use a ChatGPT sign-in",
        "# for CI on public or open-source repositories.",
        "openai-api-key: ${{ secrets.OPENAI_API_KEY }}",
    ],
}
ENGINE_HEADER = {
    "claude-cli": "# runner with the official Claude Code CLI, signed in with your own token.",
    "codex-cli": "# runner with the official Codex CLI and your own OpenAI key.",
}
ENGINE_SECRETS = {"api": SECRET, "claude-cli": "CLAUDE_CODE_OAUTH_TOKEN", "codex-cli": "OPENAI_API_KEY"}


@dataclass(frozen=True)
class WorkflowValues:
    label: str = DEFAULT_LABEL
    model: str = DEFAULT_MODEL
    effort: str = DEFAULT_EFFORT
    max_usd: str = DEFAULT_MAX_USD
    test_command: str = ""
    ref: str = DEFAULT_REF
    engine: str = "api"
    revise: bool = False  # also listen for /agent go, /agent revise and reviews requesting changes
    ci_workflow: str = ""  # and, by its name, for the repository's CI failing on issue-to-pr's pull request


def quote(text: str) -> str:
    """A YAML single-quoted scalar: the only escape inside one is a doubled quote."""
    return "'" + text.replace("'", "''") + "'"


def label_problem(label: str) -> str | None:
    if not re.match(LABEL_PATTERN, label) or ": " in label:
        return ("Use 1 to 50 letters, digits, spaces and . _ / : - , starting with a letter or digit, "
                "with no quotes, no # and no colon followed by a space.")
    return None


def max_usd_problem(value: str) -> str | None:
    if not re.match(MAX_USD_PATTERN, value):
        return "Give dollars with at most two decimals, for example 0.50."
    amount = float(value)
    if not MAX_USD_RANGE[0] <= amount <= MAX_USD_RANGE[1]:
        return f"Give an amount from {MAX_USD_RANGE[0]:.2f} to {MAX_USD_RANGE[1]:.0f} dollars."
    return None


def test_command_problem(command: str) -> str | None:
    if len(command) > TEST_COMMAND_MAX:
        return f"Keep it under {TEST_COMMAND_MAX} characters."
    if any(ord(c) < 32 or ord(c) == 127 for c in command):
        return "Keep it on one line, with no control characters."
    return None


def problems(values: WorkflowValues) -> dict[str, str]:
    """Each field that is not acceptable, with a sentence saying what is."""
    found: dict[str, str] = {}
    if p := label_problem(values.label):
        found["label"] = p
    if values.model not in MODELS:
        found["model"] = "Choose " + ", ".join(MODELS) + "."
    if values.effort not in EFFORTS:
        found["effort"] = "Choose " + ", ".join(EFFORTS) + "."
    if p := max_usd_problem(values.max_usd):
        found["max_usd"] = p
    if p := test_command_problem(values.test_command):
        found["test_command"] = p
    if not re.match(r"^[A-Za-z0-9._/-]{1,100}$", values.ref):
        found["ref"] = "A branch, tag or commit of the action's repository."
    if values.engine not in ENGINES:
        found["engine"] = "Choose " + ", ".join(ENGINES) + "."
    if values.ci_workflow and (not values.revise or not re.match(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}$", values.ci_workflow)):
        found["ci_workflow"] = "The name of your CI workflow (letters, digits, spaces, . _ -), with revisions on."
    return found


def render(values: WorkflowValues = WorkflowValues()) -> str:
    """The workflow file for these values. Raises ValueError if any is not acceptable."""
    found = problems(values)
    if found:
        raise ValueError("; ".join(f"{k}: {v}" for k, v in found.items()))
    replacements = {
        "__LABEL_RAW__": values.label,
        "__LABEL__": quote(values.label),
        "__MODEL__": values.model,
        "__EFFORT__": values.effort,
        "__MAX_USD__": quote(f"{float(values.max_usd):.2f}"),
        "__TEST_COMMAND__": quote(values.test_command),
        "__REF__": values.ref,
    }
    text = TEMPLATE
    for token, value in replacements.items():
        text = text.replace(token, value)
    if values.engine != "api":
        text = _for_engine(text, values.engine)
    if values.revise:
        text = _with_revisions(text, values.label, values.ci_workflow)
    return text


def _with_revisions(text: str, label: str, ci_workflow: str) -> str:
    """The workflow, also started by `/agent go` on an issue and `/agent revise` on its pull request from a
    maintainer, by a review requesting changes, and (with a CI workflow's name) by that CI failing on its branch.
    The job's `if:` keeps strangers and bots out before a runner even starts; the program checks again."""
    events = ["on:", "  issues:", "    types: [labeled]", "  issue_comment:", "    types: [created]",
              "  pull_request_review:", "    types: [submitted]"]
    if ci_workflow:
        events += ["  workflow_run:", f"    workflows: [{quote(ci_workflow)}]", "    types: [completed]"]
    text = text.replace("on:\n  issues:\n    types: [labeled]\n", "\n".join(events) + "\n")
    if ci_workflow:
        text = text.replace("  issues: write\n", "  issues: write\n  # To read why CI failed on its pull request.\n"
                                                 "  actions: read\n", 1)
    text = text.replace("# One run per issue at a time.\n", "# One run per issue or pull request at a time.\n")
    text = text.replace("group: issue-to-pr-${{ github.event.issue.number }}",
                        "group: issue-to-pr-${{ github.event.issue.number || github.event.pull_request.number || "
                        "github.event.workflow_run.head_branch }}")
    condition = [
        f"(github.event_name == 'issues' && github.event.label.name == '{label}') ||",
        "(github.event_name == 'issue_comment' && github.event.comment.user.type != 'Bot' &&",
        " contains(fromJSON('[\"OWNER\", \"MEMBER\", \"COLLABORATOR\"]'), github.event.comment.author_association) &&",
        " (startsWith(github.event.comment.body, '/agent go') || startsWith(github.event.comment.body, '/agent revise'))) ||",
        "(github.event_name == 'pull_request_review' && github.event.review.state == 'changes_requested' &&",
        " startsWith(github.event.pull_request.head.ref, 'issue-to-pr/issue-'))",
    ]
    if ci_workflow:
        condition[-1] += " ||"
        condition += ["(github.event_name == 'workflow_run' && github.event.workflow_run.conclusion == 'failure' &&",
                      " startsWith(github.event.workflow_run.head_branch, 'issue-to-pr/issue-'))"]
    block = "    if: >-\n" + "\n".join("      " + c for c in condition)
    return text.replace(f"    if: github.event.label.name == '{label}'", block)


def _for_engine(text: str, engine: str) -> str:
    """The API workflow, turned into one for a CLI engine: its own credential instead of the Anthropic key, and
    without the inputs that do not apply (effort; the dollar cap, since a plan is not billed per token; for
    codex, the Claude model)."""
    out = []
    for line in text.splitlines():
        stripped = line.strip()
        indent = line[: len(line) - len(line.lstrip())]
        if line == "# runner with your own Anthropic key. https://gb369rtl.github.io/issue-to-pr/":
            out += [ENGINE_HEADER[engine], "# https://gb369rtl.github.io/issue-to-pr/"]
        elif stripped.startswith("anthropic-api-key:"):
            out += [indent + x for x in ENGINE_LINES[engine]]
        elif stripped.startswith(("effort:", "max-usd:")) or (engine == "codex-cli" and stripped.startswith("model:")):
            continue
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def model_prices() -> list[dict[str, Any]]:
    """The three models with their prices per million tokens, from the same table the cost cap uses."""
    rows = []
    for model, name in MODELS.items():
        price = price_for("anthropic", model) or {}
        rows.append({"model": model, "name": name, "input": price.get("input"), "output": price.get("output"),
                     "cache_read": price.get("cache_read"), "as_of": price.get("as_of", ""),
                     "long": price.get("long_context_threshold")})
    return rows
