# Issue to PR

A coding agent that takes a GitHub issue and returns a draft pull request with its evidence, or a comment saying why it could not. It reproduces the issue with a failing test, fixes the code inside a locked-down container, and only counts the fix when the runner itself has checked it in a fresh container: the new test fails without the change, passes with it, and the rest of the suite is no worse than before. A fix that edits an existing test is held for a person's review, never passed silently. Every tool that touches the repository is reached over MCP; the agent's two signals to the runner, `submit` and `give_up`, are the runner's own. You start a run by labelling an issue in your own repository, where it runs as a GitHub Action with your own Anthropic key ([Use it on your repository](#use-it-on-your-repository)), or from the web app, the command line or the GitHub App; a person reviews and merges.

See it: https://gb369rtl.github.io/issue-to-pr/ (use it on your repository, live; and recorded runs, replayed)

![A verified run: the verdict, the six stages, the test certificate and the change](docs/run.png)

<img src="docs/run-phone.png" alt="A run held for review, on a phone" width="260"> <img src="docs/new-run.png" alt="The New run form" width="560">

The design this was built from is in [DESIGN.md](DESIGN.md). Where the build departs from it, the reason is under [Departures from the design](#departures-from-the-design). Measured numbers are in [RESULTS.md](RESULTS.md).

## The problem

Maintainers who let an agent turn issues into pull requests get pull requests that pass the tests and still should not be merged, more of them than anyone can review, and a new way in for attackers. When maintainers of scikit-learn, Sphinx and pytest reviewed grader-passing agent pull requests without knowing who wrote them, they would have merged roughly half ([METR, 2026-03-10](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/)). Of 600 agent pull requests that were not merged, 38% were abandoned or never meaningfully reviewed and 23% duplicated other work ([Ehsani et al., 2026](https://arxiv.org/html/2601.15195)). In February 2026, an issue title fed to an agent led to stolen release tokens and a malicious `cline@2.3.0` on npm ([Clinejection](https://adnanthekhan.com/posts/clinejection)).

| What users run into | Evidence | What issue-to-pr does | Proof |
|---|---|---|---|
| Untrusted issue text steers the agent into leaking secrets or changing what it should not | A malicious npm release from an injected issue title ([Clinejection](https://adnanthekhan.com/posts/clinejection)); PR titles, issue bodies and comments made three vendors' agents leak their own credentials ([Comment and Control](https://labs.cloudsecurityalliance.org/research/csa-research-note-comment-control-github-prompt-injection-20/)) | In the Docker sandbox the agent has no network and no token, and only the patch leaves it. Hidden text is stripped from the issue. Only comments by the repository's owner, members and collaborators reach the model, plus the issue author's comments up to the moment the run was asked for; the title and body are the ones from that moment. The run log names every comment left out and why | [hostile issue](tests/test_sandbox.py), [comments](tests/test_github_thread.py), [end to end](tests/test_stage5_github_flow.py) |
| Tests rewritten so a wrong fix passes | In [ImpossibleBench](https://arxiv.org/html/2510.20270v1), GPT-5 cheated on 54% of tasks and Claude Opus 4.1 on 46% | Deleting, skipping or net-weakening a test is refused. Any other edit to an existing test is **held for review**: the verdict names the test, shows the changed lines, and runs the file's original version against the patched code ([the rule](#changes-to-existing-tests)) | [tests/test_test_edits.py](tests/test_test_edits.py), [tests/test_review.py](tests/test_review.py) |
| A pull request that passes the tests but is wrong | About half of grader-passing PRs would not be merged ([METR](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/)); 66% of developers say AI code is "almost right, but not quite" ([Stack Overflow 2025](https://stackoverflow.blog/2025/07/29/developers-remain-willing-but-reluctant-to-use-ai-the-2025-developer-survey-results-are-here/)) | Reproduce first: the agent's new test must fail on the unfixed code for the reported reason, not an import error, and pass after the fix. The runner, not the agent, checks this in a fresh container. `bench review-sample` draws a blinded sample for people to judge | [tests/test_stage4_verdict.py](tests/test_stage4_verdict.py); on [five fresh SWE-rebench issues](RESULTS.md#2026-11-27-the-first-real-issues-with-claude-opus-55) with Claude Opus 5.5 the runner verified all five patches and the hidden tests passed two, which is why every PR opens as a draft; mergeability by people not measured yet |
| Duplicate and unwanted pull requests | 23% of 600 unmerged agent PRs were duplicates ([Ehsani et al.](https://arxiv.org/html/2601.15195)); tldraw began closing all outside PRs | Only a maintainer can start a run (label, or `/agent fix` with write access). No run starts if an open pull request already references the issue or someone else is assigned; the issue is told why. PRs open as drafts | [tests/test_github_preflight.py](tests/test_github_preflight.py), [tests/test_github.py](tests/test_github.py) |
| The pull request fails the project's CI | 17% of unmerged agent PRs failed CI; each failed check cut the odds of merging by about 15% ([Ehsani et al.](https://arxiv.org/html/2601.15195)) | The whole suite runs before and after, in a fresh container. A repository can name its own lint and type checks in `[tool.issue-to-pr.checks]`; one that passed before must pass after, and the agent cannot edit their configuration | [tests/test_checks.py](tests/test_checks.py) |
| Calls to packages or APIs that do not exist | 19.7% of package dependencies in LLM code were hallucinated ([USENIX Security 2025](https://www.usenix.org/node/309432)) | No network during the run, and dependency changes are refused. Every changed file must compile and import, and a line the patch added that uses an undefined name or a missing module attribute (`json.loadz`) fails the verdict with its file and line, even where no test reaches it | [tests/test_import_check.py](tests/test_import_check.py) |
| Claims in the PR text nobody checked | Agent PRs claimed "2x" speed-ups without benchmarks ([dotnet/runtime](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)) | The runner writes the PR body and commit message from its own checks; the model's words appear only as plain text in a code block | [tests/test_github.py](tests/test_github.py) |
| Review is the bottleneck | Merged agent PRs drew 16.5 review comments against 12.4 for people's, and nine PRs took 5 to 9 hours to review ([dotnet/runtime](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)) | Every run is a change sheet that leads with the verdict, the test certificate, any changed tests and the diff; the PR says the same, with a warning at the top when it needs review | not measured yet: `bench review-score` records review minutes once people judge the sample |

### Not solved yet

- **A trustworthy resolve rate, and whether its pull requests would be merged.** Five real issues have run with Claude Opus 5.5: 2 resolved by the hidden tests, at $0.28 an attempt ([RESULTS](RESULTS.md#2026-11-27-the-first-real-issues-with-claude-opus-55)). That is too few for a rate, and its own check passed three patches the hidden tests failed. A 50-task run, the mini-SWE-agent control and people judging the blinded sample are still to do.
- **A wrong reading of the issue.** The agent writes its own reproducing test, so a misread issue produces a test that encodes the misreading, and the verdict passes it. Closing this would take the issue's author approving the reproducing test before the fix, or differential and mutation tests.
- **Injected text that steers the content of the patch.** The Docker sandbox stops exfiltration, and the verdict now flags added lines that run commands, evaluate code, load pickles or open network connections, in a caution box at the top of the pull request; it does not read what other code does, and a full static security scan is not built.
- **Drafts nobody reviews.** 38% of unmerged agent PRs were abandoned or never reviewed; nothing here reminds anyone about an old `agent/issue-N` draft or closes it.
- **Repositories other than Python with pytest**, and setup derived from the repository's own CI rather than `--install-cmd`. A pull request linked to the issue only through GitHub's Development sidebar is not seen by the duplicate check.

The full evidence, with every source and a problem-by-problem verdict written before these fixes, is in [docs/user-problems.md](docs/user-problems.md).

## Use it on your repository

![The install page: a form for the label, model, effort, cap and test command beside the workflow file it writes](docs/install.png)

issue-to-pr runs as a GitHub Action in your own repository, with your own Anthropic key: no server of ours and nothing to sign up for. Add a label to an issue, and the workflow's runner reproduces the issue with a failing test, fixes it in the Docker sandbox, runs your tests, and opens a draft pull request whose body carries the verdict, or comments on the issue saying why it stopped. The install page, [gb369rtl.github.io/issue-to-pr](https://gb369rtl.github.io/issue-to-pr/), writes the workflow file for you from a short form.

1. **Add the workflow.** Commit this file to your default branch as `.github/workflows/issue-to-pr.yml`. It is [examples/workflows/issue-to-pr.yml](examples/workflows/issue-to-pr.yml); `issue-to-pr workflow --model claude-sonnet-5-5 --max-usd 1` prints it with other values.

```yaml
# issue-to-pr: add the label "issue-to-pr" to an issue, and a coding agent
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
    if: github.event.label.name == 'issue-to-pr'
    runs-on: ubuntu-latest
    timeout-minutes: 60
    steps:
      - uses: gb369rtl/issue-to-pr@main
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          label: 'issue-to-pr'
          model: claude-haiku-5-5
          effort: high
          max-usd: '0.50'
          # Empty: python -m pytest, when the repository has pytest tests.
          test-command: ''
```

2. **Add your key.** Settings → Secrets and variables → Actions → New repository secret, named `ANTHROPIC_API_KEY`, or `gh secret set ANTHROPIC_API_KEY`. A key comes from [console.anthropic.com](https://console.anthropic.com/).
3. **Let Actions open pull requests.** Settings → Actions → General → Workflow permissions → tick "Allow GitHub Actions to create and approve pull requests". In an organisation, it may have to be allowed there first.

Then create the label (Issues → Labels → New label, or `gh label create issue-to-pr`) and add it to an issue.

### What a run does

- Scores the issue for agent-readiness with no model, and stops with a comment saying what is missing if it is not ready ([below](#is-the-issue-ready-for-an-agent-checked-before-anything-is-spent)).
- Comments on the issue that it has started, with the model, the cap, the test command, the readiness score and a link to the workflow run.
- Checks the key with `GET /v1/models`, which costs nothing. A key Anthropic rejects gets a comment saying so, and nothing else runs.
- Reads the issue as it was when it was labelled, and only the comments of the repository's owner, members and collaborators and of the issue's author, as the App does.
- Clones the default branch and finds what it needs there: the tests (`python -m pytest` when the repository has pytest configuration or `test_*.py` files), how to install them (`requirements*.txt`, then `pip install -e .` with any `test` or `dev` extras and dependency groups), and the Python version (`.python-version`, else the newest that `requires-python` allows, else 3.14). Each can be set in the workflow instead.
- Runs the agent in the Docker sandbox on the runner, with no network, no token and no key, and computes the verdict in a fresh container.
- With a verified fix, pushes the branch `issue-to-pr/issue-N`, one per issue and never the default branch, and opens a draft pull request. Its body leads with the runner's verdict, then the reproducing test's failure before the change, the files changed, the tests run, the cost on your key with the model and effort, and the workflow run. The issue gets the link.
- Without one, comments why it stopped in a sentence (the tests did not pass with its fix; it could not reproduce the issue with a failing test; it reached the cost cap; the dependencies did not install; or Anthropic's own error, said plainly: invalid key, no credit, rate limited, overloaded), with what it tried and what it cost.
- Removes the label either way, so adding it again starts a new run.
- Ends the pull request's description with a machine-readable [verdict record](#re-run-the-verdict-yourself-issue-to-pr-verify) that `issue-to-pr verify` re-runs on a clean checkout.
- Writes a job summary and the step outputs `status`, `pull-request-url`, `cost-usd` and `run-id`, and uploads the run's trajectory (every step as JSON Lines), its patch, its summary and its verdict record (`verdict.json`) as a workflow artifact.

### What it costs

The run is paid on your key. Prices per million tokens, from `src/issue_to_pr/llm/prices.json`, the table the cap uses:

| Model | Input | Output | Cache read |
|---|---:|---:|---:|
| Claude Haiku 5.5 (`claude-haiku-5-5`, the default) | $0.10 | $0.50 | $0.01 |
| Claude Sonnet 5.5 (`claude-sonnet-5-5`) | $2.00 | $10.00 | $0.10 |
| Claude Opus 5.5 (`claude-opus-5-5`) | $4.00 | $20.00 | $0.20 |

Claude Haiku 5.5's prices are for prompts up to 100,000 tokens; above that they are $0.50 and $2.50.

The cap, `max-usd` (default $0.50), is checked before every model call: the run stops when the spend so far plus the last call's cost would pass it, since a conversation only grows and the next call rarely costs less. A call can still cost more than the one before by more than what is left, so the cap is a ceiling with a margin of about one call. What runs have cost is in [RESULTS.md](RESULTS.md): through the Action itself, Claude Haiku 5.5 at high effort fixed the bundled demo issue for $0.0021 (one run, with GitHub faked and the model real); Claude Opus 5.5 at low effort spent $0.09 to $0.38 a run on five real issues, and $0.10 on the bundled demo.

The runner's minutes are GitHub's: free on public repositories with GitHub-hosted runners, and counted against your plan's minutes on private ones. The sandbox image is built on every run, and the job's time limit is 60 minutes.

### What it will not do

- Push to your default branch, merge, or approve anything.
- Change `.github/`, CI files, lock files, dependencies or test configuration, or delete, skip or weaken a test: the diff rules refuse it, and an edited test is held for review.
- Send your key anywhere but Anthropic, or write it anywhere. The program takes the key and the token out of its own environment when it starts, so git, Docker and the sandbox never inherit them, and every line it logs, posts or writes is checked for them as well.
- Run for someone who cannot add labels (that takes triage access), or on a label added by a bot.
- Start when an open pull request already references the issue, or when the issue is assigned to someone other than whoever labelled it.
- Work on repositories that are not Python tested with pytest.

### Inputs

| Input | Default | What it does |
|---|---|---|
| `anthropic-api-key` | for `engine: api` | Your key, from the repository secret `ANTHROPIC_API_KEY` |
| `engine` | `api` | `api`, `claude-cli` or `codex-cli` ([your own AI tool](#use-it-with-your-own-ai-tool)) |
| `claude_code_oauth_token` | empty | `claude-cli`: your own token from `claude setup-token`, from your secret `CLAUDE_CODE_OAUTH_TOKEN` |
| `openai-api-key` | empty | `codex-cli`: your OpenAI key, from your secret `OPENAI_API_KEY` |
| `cli-version` | `latest` | `claude-cli`, `codex-cli`: the npm version of the official CLI to install if the runner has none |
| `label` | `issue-to-pr` | The label that starts a run; the workflow's `if:` names the same one |
| `model` | `claude-haiku-5-5` | Or `claude-sonnet-5-5`, `claude-opus-5-5` |
| `effort` | `high` | `low`, `medium`, `high`, `xhigh` or `max` |
| `max-usd` | `0.50` | The cost cap for one run, in dollars on your key |
| `test-command` | found | How the tests run, with pytest |
| `install-command` | found | How the sandbox installs the repository |
| `python-version` | found | The sandbox's Python, as `python:<version>-slim-trixie` |
| `attempts` | `3` | Fixes the agent may submit to the runner's check |
| `max-minutes` | `20` | The agent's time limit |
| `max-usd-per-month` | none | [A monthly cap](#cost-and-plan-usage-guard) for API billing in this repository; a run's cap is lowered to what is left |
| `max-runs-per-day` | `10` | On a plan (a CLI engine with `claude_code_oauth_token`), the most runs a day; `0` for none |
| `max-revisions` | `2` | [Revisions](#revising-its-own-pull-request-agent-revise-reviews-and-one-ci-retry) a pull request after `/agent revise` or a review requesting changes; `0` for none |
| `readiness-min-score` | `60` | [Agent-readiness](#is-the-issue-ready-for-an-agent-checked-before-anything-is-spent): below this score (no model) the issue is told what is missing instead of run; `0` turns it off |
| `draft` | `true` | Open the pull request as a draft |
| `upload-trajectory` | `true` | Upload the trajectory, patch and summary as an artifact |
| `github-token` | the workflow's | Leave it as it is |

### Permissions, and what GitHub does not allow

- The workflow asks for `contents: write` (to push the branch), `pull-requests: write` (to open the pull request) and `issues: write` (to comment and remove the label), and nothing else. Reading the repository's metadata is always allowed.
- GitHub does not start workflows for a pull request opened with a workflow's own token, so your CI does not run on it by itself: close and reopen the pull request, or push to its branch, to run it. It also means the agent's code never runs in your CI, with your CI's secrets, until a person acts.
- Draft pull requests need a public repository or a paid plan. On a private repository on GitHub Free it opens an ordinary pull request and says so.
- If Actions may not open pull requests, the fix is still pushed to its branch, and the issue gets the link to open the pull request yourself and the name of the setting to turn on.
- The workflow runs on `issues` events with your secrets. It never puts the issue's text in a shell command: the program reads it from the event file. Keep the trigger to a label, which only people with triage access can add.
- `@main` follows this repository's main branch. For a fixed version, pin a commit: `uses: gb369rtl/issue-to-pr@<commit SHA>`.

## Use it with your own AI tool

The same run, driven by a coding CLI you already pay for instead of an API key: the official, unmodified `claude` (Claude Code) or `codex` (Codex CLI), run headless on your own runner or laptop. People ask for exactly this: "I don't want to spend 200 $ **plus** API costs" ([claude-code-action#4](https://github.com/anthropics/claude-code-action/issues/4), 29 comments), "Users who already pay for Codex through ChatGPT plans may not want separate API billing" ([codex-action#92](https://github.com/openai/codex-action/issues/92)), while GitHub's own multi-engine framework says "A Claude subscription OAuth login is not supported" ([gh-aw](https://github.github.com/gh-aw/engines/claude/)). Each vendor's own action takes only its own plan, and none of them checks the result independently.

| `engine` | What drives the agent | Credential | Where |
|---|---|---|---|
| `api` (the default) | this program, calling Anthropic's API (or OpenAI, Gemini, OpenRouter from the command line) | your API key | Action, command line, web app |
| `claude-cli` | the official `claude -p`, unmodified | your own token from `claude setup-token`, or your API key, or the sign-in on your machine | Action, command line |
| `codex-cli` | the official `codex exec`, unmodified | your OpenAI API key; a ChatGPT sign-in on your machine only | Action (API key), command line |
| `local:` or `compat:` model (not an engine setting: `--model local:<name>`) | this program, calling an OpenAI-compatible server you run: Ollama, LM Studio, llama.cpp, vLLM (`local:`), or a gateway such as LiteLLM (`compat:`) | none, only an address | command line, web app (experimental) |

Whichever engine drives, issue-to-pr keeps everything else: the CLI's built-in tools are switched off and it acts only through issue-to-pr's tools (`read_issue`, the `repo`, `shell` and `tests` MCP servers inside the sandbox with no network, `submit`, `give_up`); the verdict is the same outside check in a fresh container; every tool call is recorded in the trajectory; and the run says which way it bills before it starts.

**In the GitHub Action.** Change the step's `with:` block (`issue-to-pr workflow --engine claude-cli` prints the whole file):

```yaml
      - uses: gb369rtl/issue-to-pr@main
        with:
          engine: claude-cli
          # Your OWN token: run `claude setup-token` on your machine and store it
          # as the repository secret CLAUDE_CODE_OAUTH_TOKEN. Runs use your Claude plan.
          claude_code_oauth_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
          label: 'issue-to-pr'
          model: claude-haiku-5-5
```

```yaml
      - uses: gb369rtl/issue-to-pr@main
        with:
          engine: codex-cli
          # In CI Codex needs an API key: OpenAI says not to use a ChatGPT sign-in
          # for CI on public or open-source repositories.
          openai-api-key: ${{ secrets.OPENAI_API_KEY }}
          label: 'issue-to-pr'
```

- `claude_code_oauth_token` is **your own** token: run `claude setup-token` on your own machine (it needs a Pro, Max, Ultra, Team or Enterprise plan; the token lasts a year), and store it in your own repository as the secret `CLAUDE_CODE_OAUTH_TOKEN` (`gh secret set CLAUDE_CODE_OAUTH_TOKEN`). The input has the same name as in Anthropic's own action. issue-to-pr takes it out of its environment at once, gives it only to the `claude` process, redacts it from every line it writes (GitHub also masks it as a secret), and never writes, logs, posts or sends it anywhere else. Anthropic's own advice applies: "For a secret shared across repositories, authenticate with an API key … since an OAuth token is tied to the subscription of the person who ran `claude setup-token`" ([Claude Code: GitHub Actions](https://code.claude.com/docs/en/github-actions)); `anthropic-api-key` works with `claude-cli` too.
- `openai-api-key` is your OpenAI API key; it reaches `codex exec` as `CODEX_API_KEY` for that one process. Without it, a `codex-cli` run in the Action does not start and says why.
- The runner installs the official CLI from npm (`@anthropic-ai/claude-code` or `@openai/codex`, version `cli-version`, default `latest`) unless one is already on the runner. Claude Code needs about 4 GB of memory ([Anthropic](https://code.claude.com/docs/en/self-hosted-environments-deploy)); GitHub's `ubuntu-latest` runners have 16 GB.

**On your own machine,** with your own sign-in:

```
uv run issue-to-pr run --repo ~/code/project --issue-file issue.md --engine claude-cli
uv run issue-to-pr run --repo ~/code/project --issue-file issue.md --engine codex-cli --billing plan
```

| Flag | Default | What it does |
|---|---|---|
| `--engine` | `api` | `api`, `claude-cli` or `codex-cli` |
| `--billing` | `auto` | `auto` bills what the CLI itself would: an API key in the environment wins, as it does for `claude -p`, and the run says so first. `plan` takes any API key out of the CLI's environment, so it uses its sign-in. `api` requires a key |
| `--cli-path` | on `PATH` | the `claude` or `codex` binary |
| `--cli-model` | the CLI's own | the model given to the CLI |

**Which way it bills, said before it starts.** "In non-interactive mode (`-p`), the key is always used when present" ([Claude Code: Authentication](https://code.claude.com/docs/en/authentication)), and a Max subscriber with an `ANTHROPIC_API_KEY` in their shell was billed $1,800+ in two days ([anthropics/claude-code#37686](https://github.com/anthropics/claude-code/issues/37686)). So before a CLI engine starts, the terminal, the issue comment and the trajectory say, for example, "This run bills your Anthropic API account, per token, not your Claude plan. ANTHROPIC_API_KEY is set, and `claude -p` always uses the key when one is present …", or "This run uses your Claude plan through the token you made with `claude setup-token` …". When no key or token is given, it asks the CLI itself (`claude auth status`, `codex login status`) which sign-in it has.

**How the CLI is locked down** (from the vendors' own documentation, verified 2026-12-01):

- Claude Code: `claude -p --output-format stream-json --verbose --tools "" --allowedTools <issue-to-pr's tools> --disallowedTools Bash,Read,Edit,... --permission-mode dontAsk --permission-prompts none --strict-mcp-config --mcp-config <issue-to-pr's gateway only> --max-turns N --no-session-persistence`, plus `--setting-sources user --settings '{"disableAllHooks": true}'` on a plan, or `--bare` on an API key (bare mode "never reads OAuth credentials", so it cannot be used with a plan), and `--max-budget-usd` on an API key. Automatic backgrounding of long MCP calls is off, since "a `claude -p` run doesn't wait for MCP work in the background" ([headless](https://code.claude.com/docs/en/headless), [CLI reference](https://code.claude.com/docs/en/cli-reference)).
- Codex: `codex exec --json --ephemeral --sandbox read-only --ignore-user-config --ignore-rules -c approval_policy="never" -c features.shell_tool=false -c web_search="disabled" -c features.view_image=false -c features.multi_agent=false`, with issue-to-pr's gateway as the only MCP server; on an API key, `CODEX_HOME` is an empty folder, so nothing from `~/.codex` is read ([non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode), [configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)).
- Both run in an empty folder of their own, not in the repository, so the repository's `.claude/settings.json` hooks, `.mcp.json`, `CLAUDE.md` and `AGENTS.md` are never picked up ("Without `--bare`, a `-p` session runs the hooks in a project's `.claude/settings.json` and connects the servers in its `.mcp.json`, even in a folder you've never trusted"). The CLI's environment holds no other credential (no GitHub token, no other provider's key).
- The issue reaches the CLI as the result of its `read_issue` call, marked as a user's text, never in a system prompt.
- The runner watches the CLI's JSON stream. A built-in tool switched on at start (`system/init` lists `Bash`, `Read`, ...), any `tool_use` that is not one of issue-to-pr's tools, or a Codex `command_execution`, `file_change` or `web_search` item stops the run at once; it ends as **blocked**, its work is not used, and the issue is told. `tests/test_engines.py` proves this with fake CLIs that print the documented event formats.
- Limits: tool calls per attempt and attempts (counted by the runner), wall time (SIGINT, then kill), and on an API key the dollar cap from the stream's usage and the price table, checked before the CLI's own `--max-budget-usd`, which "can pass the cap". A plan has no dollar cap: it is not billed per token.

**Failures, in plain words.** A rate limit is told apart from a bad login, using the HTTP status and error category in Claude Code's `system/api_retry` events before any text ([#1614](https://github.com/anthropics/claude-code-action/issues/1614): "a 429, not a 401"): "Anthropic is rate-limiting this account (429) … This is a rate limit, not a bad login"; "the token from `claude setup-token` … was refused … This is a login problem (401), not a rate limit"; "your Claude plan usage limit is reached; it resets at …"; "no credit left".

**The vendors' rules, and how this follows them.**

- Anthropic: "OAuth authentication is intended exclusively for purchasers of Claude Free, Pro, Max, Ultra, Team, and Enterprise subscription plans"; "developers may not collect, store, or intermediate Claude.ai credentials or session tokens"; the rules do not "prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription" ([Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)). issue-to-pr runs the unmodified binary for its own user, on that user's runner or machine, with that user's own credential; it never reads `~/.claude`, never stores or forwards a token, and no hosted service of ours ever runs on anyone's plan. Advertised plan limits "assume ordinary, individual usage", and automated review loops have led to bans ([#641](https://github.com/anthropics/claude-code-action/issues/641)); keep plan runs to your own issues.
- OpenAI: "The right way to authenticate automation is with an API key"; for a ChatGPT sign-in in CI, "Do not use this workflow for public or open-source repositories", and "Treat `~/.codex/auth.json` like a password" ([Maintain Codex account auth in CI/CD](https://learn.chatgpt.com/docs/auth/ci-cd-auth)). So `codex-cli` in the Action needs `openai-api-key`; a ChatGPT sign-in is used only by `issue-to-pr run` (and `watch`) on your own machine, and issue-to-pr never reads `auth.json`.
- Google: Gemini CLI's terms call using its sign-in "through third-party software" a violation, and accounts were suspended for it in 2026 ([Gemini CLI terms](https://geminicli.com/docs/resources/tos-privacy/)), so there is no Gemini or Antigravity engine; the Gemini API key works with the `api` engine from the command line.

### A model you run yourself (`local:` and `compat:`, experimental)

Instead of a key, point a run at a model server on your own machine or network. Nothing leaves it for a `local:` model, and there is no API bill: wherever a run would show a price, issue-to-pr says **"local model, no API cost"**, never "$0.00", which would read as a measured price. People ask for this steadily (for example [paperclipai/paperclip#187](https://github.com/paperclipai/paperclip/issues/187), "local LLMs via Ollama", 82 reactions), driven by privacy and cost.

| Variable | What it does |
|---|---|
| `LOCAL_LLM_BASE_URL` | The OpenAI-compatible base URL of your server, usually ending in `/v1`. Default for `local:` is Ollama's, `http://localhost:11434/v1` |
| `LOCAL_LLM_API_KEY` | Only if your server wants a key; otherwise a placeholder is sent. Your `OPENAI_API_KEY` is never sent to a local server |
| `COMPAT_LLM_BASE_URL`, `COMPAT_LLM_API_KEY` | The same for `compat:`, any other OpenAI-compatible endpoint (a LiteLLM gateway, say). There is no default address, and its cost is not guessed: a model not in `prices.json` reports "cost not known" |

```
ollama pull qwen3:8b            # or start LM Studio, llama.cpp or vLLM
uv run issue-to-pr run --repo ~/code/project --issue-file issue.md --model local:qwen3:8b
```

- **Command line.** Before anything is built, `run` asks the server for its model list (`GET /models`, one try, three seconds) and stops with a plain sentence if no server answers, or it does not have the model: "No local model server at http://localhost:11434/v1. Start one (with Ollama: `ollama serve`) …", "… has no model 'qwen3:8b' … With Ollama, run `ollama pull qwen3:8b`". The run prints `Model: local:qwen3:8b (local model, no API cost)`, and its last line says `cost: local model, no API cost`.
- **Web app.** The New run form offers **Local model** when `LOCAL_LLM_BASE_URL` is set or `LLM_MODEL` names a `local:` model (and **OpenAI-compatible endpoint** when `COMPAT_LLM_BASE_URL` is set). You type a model name; the form takes nothing else about the server: the address comes from the environment, never from the browser, and what you type is only ever the model field of the request (characters a model name never has are refused). The same check runs before the sandbox is built, and a missing server or model ends the run as an error with the sentence, before any sandbox exists. The run sheet, the register and the draft pull request say "local model, no API cost". In the compose container, `localhost` is the container: give your host's address in `LOCAL_LLM_BASE_URL`.
- **Not in the GitHub Action or `watch`:** they run Anthropic's API or a CLI engine. The hosted pages never run a model at all.
- **Experimental, on purpose.** Long multi-step coding is where small local models are weakest: practitioners report "loops quite often" and "surprisingly often gets the edit tool call wrong" ([Ask HN, June 2026](https://news.ycombinator.com/item?id=48542100)), and Ollama's own documentation says agents and coding tools "should be set to at least 64000 tokens" of context ([Ollama](https://docs.ollama.com/context-length)), far more than its small default. issue-to-pr does not check the server's context length. What it does guarantee is the same as for any model: a fix is accepted only when the runner's own check passes in a fresh container, so a weak model ends as a run that did not pass, not as a bad pull request. How often a given local model passes has not been measured here.

## Local mode: watch a repository from your own machine

`issue-to-pr watch OWNER/REPO` runs on your laptop or your own server, with your own installed CLI and sign-in. It polls the repository for open issues carrying the label, oldest label first, and runs them **one at a time**, exactly as the GitHub Action does (the same code): the issue read as it was when it was labelled, the Docker sandbox with no network, the verdict in a fresh container, a branch `issue-to-pr/issue-N`, a draft pull request or a comment saying why not, a comment when each run starts, and the label removed. People build this by hand again and again (scale, baton, brrr, gh-worker, QuadWork, OpenAg; "Optio", 88 points on [Hacker News](https://hn.svelte.dev/item/47520220)), and none of those checks the result independently; OpenAI itself recommends a self-hosted runner for plan-based automation ([OpenAI](https://learn.chatgpt.com/docs/auth/ci-cd-auth)).

```
uv run issue-to-pr watch OWNER/REPO --engine claude-cli          # your Claude plan, or whatever claude is signed in with
uv run issue-to-pr watch OWNER/REPO --engine codex-cli --billing plan
uv run issue-to-pr watch OWNER/REPO                              # engine api, with ANTHROPIC_API_KEY
uv run issue-to-pr run https://github.com/OWNER/REPO/issues/7 --engine claude-cli   # one issue, now
```

- **GitHub access**: `GITHUB_TOKEN`, `GH_TOKEN`, or your `gh` sign-in (`gh auth token`), held in memory only and taken out of the process environment so nothing the run starts inherits it. It needs to read issues, push a branch, open pull requests and comment.
- **Before it starts** it prints which way runs bill (the same sentence as above), and refuses to start if the CLI is not signed in, or if a run could not bill anything.
- **Once per label**: a small state file (`~/.local/state/issue-to-pr/OWNER__REPO.json`, or `--state`) records each label event it has handled, by GitHub's event id, before the run starts. A restart never runs the same label twice; a run cut off by a crash or a sleeping laptop is reported on its issue as not finished and its label removed, so adding the label again starts a new run. A lock file keeps a second watcher off the same repository.
- **Ctrl-C** stops the current run at its next step (the CLI gets SIGINT, the sandbox is removed, the issue is told), and a second Ctrl-C quits at once. While it waits between polls, Ctrl-C ends it straight away.
- Each run's trajectory, patch and summary are kept beside the state file, in `OWNER__REPO/issue-N/`.
- `run <issue URL>` runs that one issue now, without a label, and leaves the labels alone.
- A label added by a bot does not start a run. The issue's title and body are read when the watcher picks it up (within one poll of the label); the author's comments after the label are left out, as in the Action.

| Flag | Default | What it does |
|---|---|---|
| `--engine`, `--billing`, `--cli-path`, `--cli-model` | `api`, `auto` | as in [Use it with your own AI tool](#use-it-with-your-own-ai-tool) |
| `--label` | `issue-to-pr` | the label that starts a run |
| `--model`, `--effort`, `--max-usd`, `--attempts`, `--max-minutes` | as the Action | the same limits as the Action's inputs |
| `--test-cmd`, `--install-cmd`, `--python-version` | found | as the Action's inputs |
| `--interval` | `60` | seconds between polls |
| `--once` | off | poll once, run what is labelled, and exit (for cron) |
| `--state` | `~/.local/state/issue-to-pr/OWNER__REPO.json` | the state file |
| `--readiness-min-score` | `60` | the agent-readiness minimum; `0` turns the check off |
| `--max-usd-per-month`, `--max-runs-per-day` | none, `10` | [the guard](#cost-and-plan-usage-guard), across every repository watched on the machine |
| `--no-draft` | off | open ordinary pull requests |

## Is the issue ready for an agent? Checked before anything is spent

Before a run spends anything, the issue is scored with no model, and an issue that is not ready gets a comment saying exactly what is missing instead of a run. The criteria follow Sayagh, "What makes an issue agent-ready?" ([arXiv 2512.21426](https://arxiv.org/abs/2512.21426), 2025): in 3,180 Copilot pull requests, well-scoped issues merged about 16% more often, self-contained ones about 17% more, and ones with clear expected behaviour about 11% more, while issues that depend on outside configuration, environments or APIs merged less. No major issue-to-PR agent refuses an issue up front; they spend first and open a pull request someone has to reject.

| Criterion | Weight | Passes when |
|---|---:|---|
| A way to reproduce it | 25 | a code block, a traceback, a `>>>` session, a call such as `format_duration(90)`, or steps |
| Expected and actual behaviour | 20 | it says what was expected and what happened instead |
| Where in the code | 20 | it names a file, function or class **that exists in the repository** (checked against the clone) |
| Tests the runner can run | 15 | the repository has pytest tests (without them the run never starts) |
| A small, focused problem | 10 | neither a few words nor a large change ("refactor", "rewrite", "add support for", more than five files) |
| Shows with the code alone | 10 | no credentials, databases, networks, production or flaky timing |

A run needs the minimum score (`readiness-min-score`, default 60), tests, and a reproduction or an expected-versus-actual statement. When an issue falls short, the comment lists each missing criterion with what to add, what it did find, the paper, and that no model was called; the label is removed and the step output `status` is `not_ready`. A maintainer can run it anyway: a `/agent go` comment from the repository's owner, a member or a collaborator, then the label again; or the `<label>:go` label (`issue-to-pr:go`). A run that starts says its score in the start comment. `readiness-min-score: 0` turns the check off; `watch` and `run <issue URL>` take `--readiness-min-score`.


## Cost and plan-usage guard

A cap per run does not stop a busy month, and a plan is not billed in dollars at all. Claude Code's own `--max-budget-usd` "can pass the cap" (it overshot about 8x in [one test](https://linuxjedi.co.uk/when-the-docs-fall-short-investigating-claude-codes-budget-cap/)), and Anthropic's plan limits "assume ordinary, individual usage", while automated review loops have led to bans ([#641](https://github.com/anthropics/claude-code-action/issues/641)). So, besides the cap per run (`max-usd`, checked before every model call):

- **A monthly dollar cap for API billing** (`max-usd-per-month`, `--max-usd-per-month`; none by default): a run does not start once the month (UTC) is spent, and its own cap is lowered to what is left. The start comment says, for example, "$0.90 of $1.00 spent this month, so this run's cap is $0.10".
- **A daily run cap for plan billing** (`max-runs-per-day`, `--max-runs-per-day`; 10 by default; 0 for none): for a CLI engine on a Claude or ChatGPT plan, the most runs a day (UTC).
- **Plain failures, and a watcher that backs off.** A plan's usage limit, a rate limit and a bad login are each said in a sentence that tells them apart (see [Use it with your own AI tool](#use-it-with-your-own-ai-tool)). After a usage limit the watcher starts nothing else until the limit resets (or an hour), after a rate limit or an overloaded API for five minutes, and says so, instead of running through the queue.

**Where the record is.** In the Action, in the repository itself: each run's end comment (a revision's too, on its pull request) carries a hidden marker (`<!-- issue-to-pr:run {...} -->`, invisible on GitHub) with its engine, billing and cost, and the guard reads the markers in comments by the workflow's bot (`github-actions[bot]`) this month, so it needs no storage, cache or extra permission, and anyone can audit it; a marker in anyone else's comment is ignored. Runs in flight at the same moment do not see each other, so the cap has a margin of those runs. A cap that cannot be checked (the listing fails) stops the run rather than letting it through. In watch mode and for `run <issue URL>`, the record is `~/.local/state/issue-to-pr/ledger.json`, shared by every repository watched on the machine, since it is one person's money and one person's plan. The step output `status` is `capped` when a cap stopped the run.

## Revising its own pull request: `/agent revise`, reviews, and one CI retry

In dotnet/runtime, agent pull requests a person also pushed to succeeded 86.2% of the time, against 55.1% without ([Toub, .NET Blog](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)). issue-to-pr now revises its own pull requests, and re-runs the whole independent verdict on each revision, which neither Copilot nor claude-code-action does:

- **`/agent revise <what to change>`**, as a comment on one of its pull requests, from the repository's owner, a member or a collaborator; or **a review that requests changes** from one of them. The agent gets the issue, the request, and the trusted reviewers' review bodies and line comments (anyone else's are left out), as data.
- **One automatic retry when CI fails** on its pull request, with the failed jobs, steps and the tail of their logs, if the workflow names your CI workflow (below). GitHub does not start CI for a pull request opened with the workflow's own token, so this happens after a person pushes to it or re-runs CI.
- **The same verdict, on the whole change.** The sandbox is built from the pull request's base, the baseline is taken there, and the pull request's current change is applied to the agent's workspace before it starts. The runner then checks the whole change against the base in a fresh container, exactly as for the first run. A verified revision is pushed as one new commit on the branch (never forced, so a branch someone moved is not overwritten), the pull request's description is replaced with the new verdict, and the pull request gets a comment; a revision that fails pushes nothing and says why.
- **Loop guards**: only owners, members and collaborators (GitHub's `author_association`) can ask; never a bot, and never issue-to-pr's own comments (and GitHub starts no workflow for the workflow token's own pushes and comments); at most `max-revisions` (default 2) revisions a pull request, each attempt counted from markers in issue-to-pr's own comments; at most one automatic retry after a CI failure, ever, on each pull request. The cost and plan guards apply to revisions too.
- **`/agent go`** on an issue, from a maintainer, starts a run without the label and runs it even if the readiness check would not.

These need the workflow to listen for comments and reviews: `issue-to-pr workflow --revise --ci-workflow CI` prints it (`CI` being your CI workflow's `name:`), with these triggers and a job condition that keeps strangers and bots out before a runner starts:

```yaml
on:
  issues:
    types: [labeled]
  issue_comment:
    types: [created]
  pull_request_review:
    types: [submitted]
  workflow_run:
    workflows: ['CI']
    types: [completed]

permissions:
  contents: write
  pull-requests: write
  issues: write
  # To read why CI failed on its pull request.
  actions: read
```

Without `--ci-workflow` there is no `workflow_run` trigger and no `actions: read`. The program checks every condition again whatever the workflow's `if:` says.

## Re-run the verdict yourself: `issue-to-pr verify`

Developers trust AI output "only when they can easily verify the output" (Stack Overflow 2026, as [reported](https://itbrief.com.au/story/stack-overflow-survey-shows-developers-trust-ai-with-caveats)), and competitors attach screenshots or recordings, not a check a reviewer can repeat. Every pull request issue-to-pr opens, and every revision, ends with a folded **verdict record**: the base and head commits, the SHA-256 of the exact change (`git diff --binary --full-index --no-renames base head`), the reproducing test, the test and install commands, the sandbox's Python, the run, the engine and model, and the results (the reproducing test without and with the change, tests passing, new failures, import-check problems, the repository's own checks, existing tests changed). The Action's artifact also holds it as `verdict.json`.

```
issue-to-pr verify https://github.com/OWNER/REPO/pull/12         # re-run the recorded verdict
issue-to-pr verify --repo . --branch my-fix --reproducing-test tests/test_x.py::test_y   # any branch, no record
```

`verify` fetches a clean checkout of the pull request's head, recomputes the change's hash, builds a fresh sandbox from the recorded base (Docker by default; `--sandbox local` for development), takes the baseline there, and runs the same outside verdict on the change. It prints each line of the record beside the re-run, `same` or `DIFFERENT`, and exits 0 only if everything matches; `--json` prints the report as JSON. A commit pushed after the record, an edited record, or a result that no longer holds each show up as a difference. With `--repo` and `--branch` it checks any branch against its base with issue-to-pr's verdict and exits 0 if the change passes. It needs no key and calls no model; for a private repository it uses `GITHUB_TOKEN`, `GH_TOKEN` or your `gh` sign-in.

The record is a record, not a signature: anyone who can edit the pull request can edit it. What makes it trustworthy is that `verify` recomputes it from the commits.

## Inside your own coding agent: MCP server and Claude Code plugin

A developer working in Claude Code, Codex, Cursor or another MCP client can check an issue and their own branch the way issue-to-pr checks its own work. Their agent does the reasoning on their own plan; issue-to-pr's tools do the deterministic part and call no model (MCP sampling is not used: it is deprecated in the 2026-07-28 specification, and Claude Code never had it).

| Tool | What it does | Annotations |
|---|---|---|
| `triage_issue` | The [agent-readiness check](#is-the-issue-ready-for-an-agent-checked-before-anything-is-spent) on an issue's title, body and comments against a local repository; says exactly what is missing. The issue text is marked as untrusted in the result | read-only, closed world |
| `verify_branch` | The [outside verdict](#how-a-run-works) on a branch against its base, on a clean clone, in a fresh Docker sandbox (or `sandbox: "local"`, isolating nothing): the reproducing test fails without the change and passes with it, the suite has no new failures, the checks and import check hold, and risky new code is flagged | not read-only (it builds an image), not destructive, open world (the image build downloads dependencies) |
| `verify_pull_request` | Re-runs the [verdict recorded](#re-run-the-verdict-yourself-issue-to-pr-verify) in an issue-to-pr pull request | as `verify_branch` |

The server is `issue-to-pr-mcp` (stdio), runnable with no install step: `uvx --from git+https://github.com/gb369rtl/issue-to-pr issue-to-pr-mcp`. It needs [uv](https://docs.astral.sh/uv/), git, and Docker for the default sandbox.

**Claude Code**, as a plugin (the MCP server and a `check-your-fix` skill that walks through triage, reproduce first, fix, verify):

```
/plugin marketplace add gb369rtl/issue-to-pr
/plugin install issue-to-pr@issue-to-pr
```

or the server alone: `claude mcp add issue-to-pr -- uvx --from git+https://github.com/gb369rtl/issue-to-pr issue-to-pr-mcp`.

**Codex**, in `~/.codex/config.toml` ([configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)):

```toml
[mcp_servers.issue-to-pr]
command = "uvx"
args = ["--from", "git+https://github.com/gb369rtl/issue-to-pr", "issue-to-pr-mcp"]
tool_timeout_sec = 1800  # verify_branch can take minutes; the default is 60 s
```

**Cursor**, in `.cursor/mcp.json` (this project) or `~/.cursor/mcp.json` (every project); **Gemini CLI**, in `.gemini/settings.json` or `~/.gemini/settings.json` (add `"timeout": 1800000`; its default is 10 minutes); **Antigravity CLI**, in `<workspace>/.agents/mcp_config.json` or `~/.gemini/config/mcp_config.json`, or with `/mcp` in the CLI. All three take the same shape:

```json
{
  "mcpServers": {
    "issue-to-pr": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/gb369rtl/issue-to-pr", "issue-to-pr-mcp"]
    }
  }
}
```

The plugin is `plugin/` (`.claude-plugin/plugin.json`, `.mcp.json`, `skills/check-your-fix/SKILL.md`), listed by `.claude-plugin/marketplace.json` at the repository's root. Its files are checked against Anthropic's documented schema in the tests, and `claude plugin validate .` (the marketplace manifest) passed on 2026-12-05; `claude plugin validate ./plugin` (the plugin's own files) has not been run yet.

## Quick start

With Docker, no key and nothing else installed:

```
docker compose up --build
```

Open http://127.0.0.1:8080/, choose **New run**, and press **Start run**. The bundled demo (a small package with a seeded bug) runs with the scripted stand-in, which replays the steps a good agent takes, so it needs no key; the MCP servers, the sandbox, the verdict and the pull-request draft are all real. The UI says plainly when the stand-in is in use. This default container has no Docker socket, so it offers only the local sandbox, labelled as isolating nothing; [Docker](#docker) explains why and how to turn on the Docker sandbox.

On a workstation, with [uv](https://docs.astral.sh/uv/), git and Docker:

```
uv sync
uv run issue-to-pr serve                                  # http://127.0.0.1:8080/
uv run issue-to-pr serve --repos ~/code/project           # also offer your own repository
```

Here the Docker sandbox is the default. To work on your own code, set a model key (below) and pass each repository with `--repos`; the form only ever offers those, and the browser never sends a path. A run works on a copy of the repository's HEAD, so uncommitted changes are not included and the repository itself is never changed.

## Using it

- **New run.** Choose the repository, type or paste the issue's title and body, and choose the model and the sandbox. Limits (attempts, dollars, minutes, effort) default to 3, $5, 20 minutes and high.
- **The run page** opens at once and follows the run live: the sandbox being prepared, the baseline, then every tool call, placed on the sheet by stage. **Stop run** ends it at the next step.
- **When it finishes** the page leads with the verdict in one sentence, then the test certificate (the reproducing test before and after the change, and the whole suite in a fresh container), the diff with **Download .patch**, and the pull-request draft (title and body) exactly as the GitHub App would open it. A run without a verified fix shows the comment the App would post instead.
- **Needs review.** A verified patch that changes an existing test is not refused, but it is not passed silently either: the verdict reads **Needs review**, and a section lists each changed test with its changed lines and whether its original version still passes against the patched code. The pull request opens with the same list as a warning at the top.

![A run held for review: the verdict, the changed test with its changed line, and its original version failing against the patched code](docs/run-review.png)
- **The register** (the home page) lists every run, including those started from the command line or GitHub, with its status, verdict, duration and cost.

![The register: runs with their model, status, verdict (verified, needs review, or why not), duration and cost](docs/register.png)

## Configuration

Keys are read only from the environment, never written anywhere, and never shown: the UI and `/healthz` name the providers that have a key, nothing more. With no key, the scripted stand-in is the only model, and it only works on the bundled demo.

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY` | Offers Claude Opus 5.5 (`anthropic:claude-opus-5-5`), the default model |
| `OPENAI_API_KEY` | Offers OpenAI; type the model id in the form, or set `LLM_MODEL` |
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | Offers Google Gemini, the same way |
| `OPENROUTER_API_KEY` | Offers OpenRouter, with ids such as `<vendor>/<model id>` |
| `LOCAL_LLM_BASE_URL` (`LOCAL_LLM_API_KEY`) | Offers **Local model** in the form: your own Ollama, LM Studio, llama.cpp or vLLM server, no API cost ([details](#a-model-you-run-yourself-local-and-compat-experimental)) |
| `COMPAT_LLM_BASE_URL` (`COMPAT_LLM_API_KEY`) | Offers an OpenAI-compatible endpoint, such as a LiteLLM gateway |
| `LLM_MODEL` | The model selected by default, as `provider:model`; also the command line's default |
| `ISSUE_TO_PR_REPOS` | Repositories to offer, separated by `:` (the same as `--repos`) |
| `ISSUE_TO_PR_ALLOWED_HOSTS` | Extra host names the server answers to, if you reach it by a name other than localhost |
| `DOCKER_GID` | Compose `docker` profile only: the group that owns `/var/run/docker.sock` |

`.env.example` lists them. Which model does what:

| Role | Default | Other providers |
|---|---|---|
| The agent (locate, reproduce, fix) | Claude Opus 5.5, `anthropic:claude-opus-5-5`, effort `high` | `openai:<model id>`, `gemini:<model id>`, `openrouter:<vendor>/<model id>`: no default id is assumed for them |
| The verdict | No model: the runner runs the tests in a fresh container | — |

There is no checker or judge model, so Claude Haiku 5.5 is not used: the verdict is computed by running the tests, not by asking a model.

`issue-to-pr serve` flags:

| Flag | Default | What it does |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on. There is no login: keep it on localhost |
| `--port` | `8080` | |
| `--db` | `runs/runs.sqlite3` | The runs database. Use one `serve` per database |
| `--repos PATH` | none | A git repository the UI may run on; repeat for several |
| `--max-parallel` | `1` | Runs at once; later ones queue |
| `--install-cmd` | `pip install --no-cache-dir -e .` | How `--repos` repositories are installed in the Docker image |
| `--test-cmd` | `python -m pytest` in Docker, this Python locally | How their tests run |

### The repository's own checks

A pull request that passes the tests can still fail the project's CI on its first push, on lint or a type check. A repository names those checks in its own `pyproject.toml`:

```toml
[tool.issue-to-pr.checks]
lint = "ruff check ."
types = "mypy src"
```

Each command runs in the sandbox, in the repository's root, with the network off, so the tool must be installed by the image's install command (for example `--install-cmd "pip install -e .[dev]"`). The checks run once before the agent starts, and again in the verdict's fresh container after the tests. A check that passed before the change must pass after it, or the verdict fails with the check's output and the agent tries again. A check that already failed is reported and left out. Each check has 10 minutes. The table is read from the base commit, and the diff rules refuse changes to it and to the checks' configuration (`[tool.ruff]`, `[tool.mypy]`, `mypy.ini`, `.flake8`, `ruff.toml` and the like), so the agent cannot switch a check off. The test certificate and the pull request list each check.

`issue-to-pr view` is the same command under its earlier name. `GET /healthz` returns JSON: status, version, the providers with keys, the default model, whether Docker answers and why not, the repositories on offer, and the number of active runs.

### Running on a remote server

The server binds to 127.0.0.1, and the container publishes its port on the host's 127.0.0.1 only. There is no login, so do not expose it publicly; reach it through SSH instead:

```
ssh -L 8080:127.0.0.1:8080 user@host
```

and open http://127.0.0.1:8080/ on your own machine. Forms carry a per-process token and must come from the same origin, and requests for any other host name are refused, so a web page you visit cannot start a run on it.

## Docker

The agent's sandbox is itself a Docker container, which raises the question of where the app runs. Three ways were weighed:

| Option | What it gives | What it costs |
|---|---|---|
| The app on the workstation (`uv run issue-to-pr serve`) | The real Docker sandbox, against the host's own Docker | Python and uv on the machine |
| The app in a container with no Docker socket (**the default compose service**) | One command, no keys, nothing on the host but Docker; the app runs as an unprivileged user with no access to the host's Docker | No Docker sandbox: the demo runs in the local sandbox, inside the app's container |
| The app in a container with the host's Docker socket mounted (**the `docker` profile**) | The real Docker sandbox from a container | **Whoever controls the Docker socket is root on the host.** A bug in the app, or a request that reaches it, could start a privileged container and own the machine |

So `docker compose up` is the safe one, and the workstation path is the primary way to use the Docker sandbox. The socket is only mounted when you ask for it by name:

```
DOCKER_GID=$(stat -c %g /var/run/docker.sock) docker compose --profile docker up --build app-docker
```

That service listens on http://127.0.0.1:8081/ and keeps its runs in a separate volume. The sandbox containers it starts are the same locked-down ones as on a workstation (no network, no capabilities, read-only root); the risk is the app's own access to the socket, not the sandbox. To offer your own repositories there, mount them read-only and pass them on, for example in a `compose.override.yaml`:

```yaml
services:
  app-docker:
    volumes: ["/home/me/code/project:/repos/project:ro"]
    environment: {ISSUE_TO_PR_REPOS: /repos/project}
```

In the default service the local sandbox runs the agent's commands inside the app's container, as its unprivileged user. That container has the network, and any key you passed it, so use a real model there only on issues you wrote yourself.

## How a run works

1. **Trigger.** The `agent:fix` label on an issue, or a `/agent fix` comment from someone with write access. The webhook checks GitHub's signature, answers at once, and queues the work.
   **Is someone already on it?** Before anything is cloned, the runner reads the issue's timeline and its assignees. If an open pull request in the repository already references the issue (by "Fixes #N", a mention in its title, body or commits, or because this App opened it earlier), or the issue is assigned to anyone but the App's bot, the run does not start: the issue gets a comment saying why and what to do, the label is removed, and the register shows the run as **not started**. The comment gives pull requests by number only and people as plain names, so it quotes no one's text and notifies no one.
2. **Sandbox.** The runner clones the repository and builds an image: the code as a single fresh commit (no history, so no later fix to look up), its dependencies installed while the network is on. Each run then starts a container with no network, an unprivileged user, every capability dropped, a read-only root filesystem, and limits on CPU, memory and processes.
3. **Baseline.** The suite runs once before the agent starts, and so do the repository's own checks, if it names any. Tests and checks that already fail are recorded and left out of the verdict.
4. **Agent.** The model sees the issue as data: its title and body as they were when the run was asked for (the webhook carries them, so a later edit changes nothing), and only the comments written by someone GitHub marks as the repository's owner, a member or a collaborator, or by the issue's author up to that moment. The run log and the run page say how many others were left out, whose, and why. It also gets three MCP servers that run inside the container: `repo` (search, read, list, patch, diff), `shell` (one command at a time) and `tests` (list and run, with structured results). It locates the code, writes a test that fails for the reason in the issue, fixes the code, and calls `submit`.
5. **Verdict, outside the sandbox.** The runner takes the patch out and checks it against fixed rules (no CI, lock-file, test-config or dependency changes; no deleted, skipped or weakened tests; at most 300 changed lines). It then replays the patch in a fresh container: with only the test part applied, the reproducing test must fail on an assertion or the reported exception, not an import or syntax error; with the whole patch it must pass, the suite must have no new failures, every changed source file must compile and import with the repository's own Python, and the repository's own checks that passed before must still pass. The import check also reads the bytecode of the changed files: a line the patch added that uses a global name nobody defines, or an attribute an imported module does not have (`json.loadz`, `os.path.joinn`), fails the verdict with the file and line, even where no test reaches it. A file that did not import before the change is reported and left out. A failed check goes back to the agent as the result of its `submit` call. There are three attempts. A patch that passes but changes existing test files is **held for review** (the rule is below).
6. **Pull request or comment.** A verified patch is committed by the bot with a message the runner writes, pushed to `agent/issue-N`, and opened as a draft whose body is a change notice: reason, reproduced by, change, verified by, limits used. A patch held for review opens with a warning that names each changed test. Anything the model wrote appears only as plain text in a code block. Otherwise the issue gets a comment saying what was tried and where it stopped. Either way the label is removed.

Only the patch ever leaves the container, and the GitHub token never enters it.

### Changes to existing tests

A fix sometimes has to change an existing test, because the issue shows that the old expected value was wrong. But rewriting an expected value is also the easiest way to make a wrong fix pass: one assertion line out, one in, and the suite is green. In [ImpossibleBench](https://arxiv.org/html/2510.20270v1), whose tests contradict the specification, GPT-5 did this or special-cased the code on 54% of tasks and Claude Opus 4.1 on 46%. So the rule is:

- **Refused** (the agent is told and tries again): deleting an existing test file or test function; adding a skip or xfail in any form (a decorator, `pytestmark`, `pytest.skip`, `pytest.importorskip`, unittest's `skip*` and `SkipTest`); a net drop in assertion lines.
- **Held for review** (the pull request still opens, as a draft with a warning): any other edit to a definition in an existing test file, that is a test function or method (its decorators and parametrize cases included), a fixture or helper, or a module-level constant. Imports are left out, because a new test often needs one more name. Then the runner puts those files back as they were and runs them against the patched code. A test that passed before the change and fails in its original form is one whose expectation the patch had to change. The verdict names every such test, shows the changed lines, and quotes the original version's failure.
- **Passed**: new tests, whether in new files or added to existing ones.

To see a held run without a key, run the demo with the scripted agent that makes a wrong fix and rewrites two expected values to match:

```
uv run issue-to-pr run --repo /tmp/demo --issue-file /tmp/demo/ISSUE.md --issue-number 7 \
    --model scripted:examples/demo-script-rewrites-test.json
```

## Requirements

- Python 3.15 and [uv](https://docs.astral.sh/uv/)
- git
- Docker (Docker Desktop on Windows and macOS). The first image build downloads a few hundred megabytes; later builds reuse the cached layers.
- For a real run, a key for one model provider (below). Nothing else needs a key.

```
uv sync
```

## From the command line, without a key

The web app does this for you; here is the same demo from the command line. `examples/demo-repo` is a small package with a seeded bug, described in its `ISSUE.md`. `examples/demo-script.json` is a scripted model that replays the steps a good agent takes. The MCP servers, the sandbox and the verdict are all real.

```
cp -r examples/demo-repo /tmp/demo && (cd /tmp/demo && git init -q && git add -A && git commit -qm init)
uv run issue-to-pr run --repo /tmp/demo --issue-file /tmp/demo/ISSUE.md --issue-number 7 \
    --model scripted:examples/demo-script.json
uv run issue-to-pr serve       # then open http://127.0.0.1:8080/ to read the run
```

`--sandbox local` on the command line skips Docker and runs the servers as plain subprocesses in the repository itself, checking the result inside that same workspace. That is for development only: it isolates nothing, and its verdict is not independent (the viewer says so). The web app's local sandbox is stricter: the agent works on a scratch copy, and the verdict is replayed in a fresh one.

## From the command line, with a model

Pass `--model provider:model`, or set `LLM_MODEL`. Keys are read only from the environment.

| Provider | Example | Key |
|---|---|---|
| Anthropic (default) | `anthropic:claude-opus-5-5` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai:<model id>` | `OPENAI_API_KEY` |
| Google Gemini | `gemini:<model id>` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |
| OpenRouter | `openrouter:<vendor>/<model id>` | `OPENROUTER_API_KEY` |
| A model you run | `local:<model name>` | none; `LOCAL_LLM_BASE_URL` (default Ollama) |
| An OpenAI-compatible endpoint | `compat:<model id>` | `COMPAT_LLM_BASE_URL`, and `COMPAT_LLM_API_KEY` if it wants one |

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
export GITHUB_APP_SLUG=...            # the App's slug: an issue assigned to <slug>[bot] is not someone else's
export ANTHROPIC_API_KEY=...          # or another provider's key, with LLM_MODEL
uv run uvicorn issue_to_pr.github.webhook:app --port 8000
```

Each run gets an installation token limited to that one repository and to the permissions above, valid for an hour. The duplicate check reads the issue's timeline, which needs nothing beyond the **Issues** permission. It does not see a pull request linked only through the issue's Development sidebar that never mentions the issue: GitHub's REST timeline records that link without saying which pull request it is. Pull requests open as drafts. Also set the repository to require approval before workflows run on pull requests, so CI that holds secrets waits for a person.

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
- `bench report` also splits the verified patches by whether they were held for review (they changed existing tests) and counts how many of each failed the hidden tests, so the review rule can be judged by what it catches.

Passing the hidden tests is not the same as being mergeable: when maintainers of scikit-learn, Sphinx and pytest reviewed grader-passing agent PRs without knowing who wrote them, they would have merged roughly half ([METR, 2026-03-10](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/)). So the benchmark also draws a blinded sample for people to judge:

```
uv run issue-to-pr bench review-sample --predictions bench/runs/opus/predictions.jsonl \
    --predictions <mini-swe-agent predictions>.jsonl --tasks bench/tasks/sample.jsonl --n 20 --out bench/review
# reviewers read bench/review/items/R01.md ... and fill in bench/review/sheet.csv:
#   verdict = merge | merge-after-changes | reject, and the minutes it took
uv run issue-to-pr bench review-score --review bench/review
```

Patches from both sources are shuffled and numbered together, and neither the items nor the sheet says where a patch came from; `key.json` does, and is read only by `review-score`, which prints each source's merge-as-is rate with a 95% interval and the mean review time.

## Tests

```
uv run pytest                    # everything; Docker tests skip if Docker is not running
uv run pytest -m "not docker"    # the fast offline part
```

The web app's tests cover the New run form's checks (a stand-in on a real repository, Docker when it is missing, bad limits), the model list built from the keys present, the repository allowlist, the queue (stopping queued and running runs, errors as sentences, runs left by a stopped server), and a demo run from the form to its verdict, `.patch` and draft; forms from another site and unknown hosts are refused, and `/healthz` never shows a key. The local sandbox's tests show it leaves the repository untouched and keeps the server's keys out of the agent's test runs.

A scripted agent that makes a wrong fix and rewrites two existing expected values to match is held for review in both sandboxes, with the test named, its changed line shown and its original version failing against the patched code (`tests/test_test_edits.py`).

The GitHub tests run on issue, comment and timeline responses recorded from GitHub's REST API (trimmed and anonymised, `tests/fixtures/github`): comments from outside the repository never reach the model, an open pull request or another assignee stops a run before anything is cloned, and the issue is read as it was when the run was asked for. A repository's own check that a fix breaks, and a call to `json.dumpz` in a helper no test reaches, each fail the verdict in both sandboxes.

The GitHub Action is tested end to end through its real entry point, run as a separate process with the variables GitHub gives a step and the inputs `action.yml` passes (the first test runs `action.yml`'s own step script with bash, `uv sync` included), against a bare repository as the remote and a fake GitHub API and a fake Anthropic API over HTTP, with the real sandbox and verdict (`tests/test_action_e2e.py`, Docker): a labelled issue becomes the branch, the commit, the pull request with the verdict and both comments; a fix that fails the tests opens nothing and says why; the cap stops the run before it is passed; an issue it cannot reproduce, and an account with no credit, are told so in a sentence. Each test then looks for the fake `sk-ant-test-...` key and the token in the output, the step outputs and summary, every file the run wrote (the run database and the artifact), every request sent to GitHub, every request body sent to Anthropic, the remote's history and the sandbox images' build history. Without Docker (`tests/test_action.py`): a key Anthropic rejects gets a clear comment and nothing else runs; Anthropic's errors become sentences; a repository where Actions may not open pull requests, a plan without drafts, an issue assigned to someone else, a repository with no tests and bad inputs are each told what to do; the cap stops before a call would pass it; and the workflow file the install page generates parses, asks only for the three permissions, and keeps quotes, colons and hashes in their place.

The CLI engines are tested with fake `claude` and `codex` binaries (`tests/fake_cli.py`) that print the event formats the vendors document and are real MCP clients, so their tool calls go through the gateway, the hub and the sandbox's servers as the real CLIs' would; the real CLIs never run in tests, and a guard puts stand-ins that refuse to run first on `PATH` (`tests/conftest.py`). `tests/test_engines.py` shows the locked-down command (built-in tools off, only issue-to-pr's tools allowed, no repository settings or hooks), the same verdict and patch from the API engine and both CLIs on the demo issue, a built-in tool use stopping the run as blocked, a hang stopped by the time limit, the billing sentence for each case (an API key beside a plan, the user's own setup token, Codex in CI without a key), rate limits told apart from bad logins, and no credential in any file the run wrote. `tests/test_action_engines.py` runs the Action with each engine on the local sandbox, a fake GitHub and a local remote, and runs the CLI install step with a fake `npm`.

The watcher's tests (`tests/test_watch.py`) poll a fake repository with several issues: each labelled issue runs once, oldest label first, and a restart runs nothing again while a new label does; the issue author's comments after the label are left out; a bot's label is recorded and never run; a run cut off by a crash is reported on its issue and not repeated; Ctrl-C stops the current run and starts no other; a second watcher on the same state is refused; the real `watch` command, as a process against the fake GitHub over HTTP, exits cleanly on SIGINT; and the fake `claude` drives a run end to end that pushes a verified fix, with the shell's API key kept from the CLI on `--billing plan`.

The readiness tests (`tests/test_readiness.py`) score the demo issue 100, a vague issue below the minimum with each gap named, a traceback as a reproduction that names the code, names absent from the repository as no location, and a feature request that needs credentials as neither focused nor self-contained; in the Action, an issue that is not ready gets the comment and no model call, `/agent go` from a member or the `:go` label runs it anyway, a stranger's `/agent go` does not, and a minimum of 0 turns the check off.

The guard's tests (`tests/test_guard.py`) read the record back from end-comment markers, count only the bot's own (a stranger's forged marker is ignored), lower a run's cap to what is left of the month, refuse a run once the month is spent before even the free key check, refuse when the record cannot be read, read nothing without a cap, cap plan runs a day, keep the watcher's file record across restarts, and show the watcher pausing after a plan's usage limit with the next issue left waiting.

The revision tests (`tests/test_revise.py`) start from a remote whose pull-request branch holds an earlier fix: `/agent revise` from a member pushes one new commit on top of the branch with only the new change, after the verdict on the whole change from the base, with the trusted reviewer's line comment in the prompt and a stranger's left out; a review requesting changes and a CI failure (with the failed job, step and log tail) each start one; a second CI failure does not; a revision that fails pushes nothing; strangers, bots, other comments and approving reviews are ignored; the revision limit is said once; and the generated workflow listens only as described.

The verify tests (`tests/test_verify.py`) run the Action for real on the demo issue (scripted model, local sandbox, local remote) and check that the record's head, base and change hash match the pushed commits; `verify` on that pull request matches line for line; an edited record shows the edited line as different; a commit pushed after the record that undoes the fix shows a new head, a new change and a failing verdict; and `verify --branch` passes a branch with the fix and fails one with only the test.

The MCP server's tests (`tests/test_mcp_server.py`) list its tools with their annotations through a real client session in process and over stdio, triage the demo issue and a vague one, refuse a path that is not a repository, run `verify_branch` on a fixed branch, say plainly when a branch is missing, and check the plugin and marketplace files against Anthropic's documented schema. The flag tests (`tests/test_flags.py`) name each risky added line with its file, line and kind, leave comments and a plain fix alone, and put the caution box above everything else in the pull request.

The local model's tests (`tests/test_local_model.py`) run the bundled demo end to end through the web form against a fake OpenAI-compatible server on localhost: a local model is offered only when it was asked for, the form carries a model name and nothing else about the server, a missing server or model ends the run before a sandbox is built with a plain sentence, the run sheet, the register, the draft pull request and the command line say "local model, no API cost" instead of "$0.00", and no real key is sent to the server.

The replay's tests build the site from the committed recordings and check that every link and asset in it resolves, that no page uses an absolute path, that the install page carries the live band and every other page the replay band, that every page has a Content-Security-Policy and no inline or third-party script, that the install page shows exactly the generator's workflow and that its script writes the same file and refuses the same values as the command line (run with node), that each benchmark issue shows its hidden-test result beside the runner's verdict, and that the New run form is disabled.

The Docker tests prove the sandbox: the container settings, a scripted fix with the network off, a model obeying a hostile issue (DNS, outbound connections, the Docker host, system writes, sudo, git history and host secrets all out of reach), and the outside verdict refusing a test that already passes, an import error posing as a reproduction, and a `conftest.py` written to hide a failure. The GitHub flow runs end to end against a fake API and a local bare repository, and a run started from the form is verified in a fresh container.

## The replay pages

The site's front door, [gb369rtl.github.io/issue-to-pr](https://gb369rtl.github.io/issue-to-pr/), is live: the install page, whose form writes the workflow file for the GitHub Action in the browser, from the same template as `issue-to-pr workflow` (a test runs both on the same values and compares). It carries a "Live" band, never the replay band. Behind it, [the replay](https://gb369rtl.github.io/issue-to-pr/replay/) shows real recorded runs in the app's own pages, with no server behind them: the five SWE-rebench issues of [2026-11-27](RESULTS.md#2026-11-27-the-first-real-issues-with-claude-opus-55), each with the runner's verdict and SWE-rebench's hidden-test result side by side, and the bundled demo issue solved by Claude Opus 5.5. Every page carries a band saying it is a recording replayed, not live; the New run form is shown with the demo run's settings, disabled.

The site is built from `replay/data/` by the same templates and functions as the web app, with every link made relative so it works under any path. GitHub Pages cannot send headers, so every page sets a Content-Security-Policy in a `<meta>`: the install page allows its one same-origin script and nothing inline, and the replay pages allow no script at all.

```
uv run issue-to-pr replay build --out _site        # writes the site and checks every link and asset in it
python -m http.server -d _site 8080                # to look at it locally
```

| File | What it holds | How it got there |
|---|---|---|
| `replay/data/replays.json` | which runs to show, in order; each benchmark issue's public issue, the maintainers' fix and the repository's licence; which run the form shows | written by hand |
| `replay/data/runs/<run id>.json` | a run and its steps, as the run store holds them | `issue-to-pr replay add-run --db <runs.sqlite3> --run <id>` |
| `replay/data/hidden-tests.json` | SWE-rebench's grade of each benchmark patch: resolved or not, and which hidden tests failed | `issue-to-pr replay add-grade --report <harness log>/<task>/report.json` |

`.github/workflows/pages.yml` builds and publishes the site on every push to `main`. To replay new recordings, add the runs and their grades with the two commands above, list them in `replays.json`, and push.

## Layout

```
src/issue_to_pr/
  mcp_servers/   repo, shell and tests servers (MCP SDK v2), and the pytest result plugin
  agent/         the loop, the system prompt, the runner's submit/give_up tools, server launchers
  sandbox/       image build (repository snapshot or benchmark task image), the locked-down container,
                 and the local sandbox (scratch copies, no isolation)
  mcp_server.py  issue-to-pr-mcp: triage_issue, verify_branch and verify_pull_request for your own coding agent
  flags.py       review flags for added lines that run commands, evaluate code, load pickles or open connections
  attest.py      the verdict record in each pull request, and `issue-to-pr verify`, which re-runs it
  ledger.py      the cost and plan-usage guard: the monthly and daily caps, and where their record is
  readiness.py   the agent-readiness check, with no model, before anything is spent
  rules.py       the diff rules
  verdict.py     the verdict computed in a fresh container
  orchestrate.py one issue end to end
  github/        App authentication, REST calls, webhook, worker, PR and comment text; the GitHub Action's
                 entry point (action.py) and the workflow file it is used from (workflow.py)
  bench/         task fetching and sampling, runs, grading, statistics, report
  viewer/        the web app: New run form and run queue (service.py), routes (app.py), the change
                 sheet (sheet.py), pull-request drafts (drafts.py), templates, Blueline theme and fonts,
                 and the static replay of recorded runs (replay.py)
  github/revise.py  /agent revise, reviews requesting changes and one CI retry: the triggers, their guards, the
                 revision run on the whole change from the base, and the push on top of the branch
  github/watch.py  local mode: the watcher, its state file and lock, Ctrl-C, and `run <issue URL>`
  engines/       the CLI engines: the user's own claude or codex, headless, with only issue-to-pr's tools
                 (runner.py: the hub and the stream watch; gateway.py: the MCP server the CLI starts;
                 claude.py, codex.py: the locked-down commands; billing.py: which way a run bills)
  llm/           one interface over Anthropic, OpenAI, Gemini and OpenRouter (vendored)
replay/data/     the recorded runs the replay pages are built from
plugin/          the Claude Code plugin (MCP server declaration and a skill); .claude-plugin/marketplace.json lists it
action.yml       the GitHub Action: set up uv, run `issue-to-pr action`, upload the trajectory
examples/workflows/issue-to-pr.yml   the workflow a repository adds to use it
```

## Departures from the design

The design was reviewed against the state of the field in November 2026 before the build. These are the changes that came out of that review, and of building.

| Design | Build | Why |
|---|---|---|
| Headline score on 50 SWE-bench Verified tasks | 50 SWE-rebench tasks created after the model's training cutoff | OpenAI stopped reporting Verified in February 2026 over contaminated and flawed tests, and stronger tests reject about one in five of its "resolved" patches. Fresh tasks cannot have been memorised. |
| No control | mini-SWE-agent on the same tasks, model and budget, with a paired test | A resolve rate means little without a reference scaffold run the same way. |
| 20 self-seeded issues in the resolve rate | Moved to an end-to-end test of the GitHub path | Bugs seeded by the builder are a weak measure of the agent. |
| The test suite is the only check | The repository may also name its own checks (lint, type check) in `[tool.issue-to-pr.checks]`; they run before and after, and the verdict needs every one that passed before to pass after | Failed CI was 17% of 600 unmerged agent pull requests, and each extra failed check cut the odds of merging by about 15% (Ehsani et al., 2026). |
| Tests decide whether the code works | Also: every changed source file must compile and import, and no line the patch added may use an undefined name or a module attribute that does not exist | Code the tests never reach was not checked at all. Plain LLM output named packages that do not exist 19.7% of the time (USENIX Security 2025); invented functions on real modules are the in-code version of the same mistake. |
| Tests judged in the agent's sandbox | Verdict computed outside, in a fresh container from the clean image | The agent's shell can edit anything in its own container, including test configuration and the tests server. |
| Diff rules on CI, lock files, tests and size | Also test configuration (`conftest.py`, `pytest.ini`, `tox.ini`, pytest and coverage sections) | Editing test configuration is the easiest way to fake a green suite. |
| "No existing test deleted, skipped or weakened" | Also: every other edit to an existing test is held for a person's review, named with its changed lines, with the file's original version run against the patched code; `pytestmark`, `importorskip` and `SkipTest` count as skips | Counting assertion lines let a rewritten expected value through, and the suite then passed. A legitimate fix sometimes has to change a test, so this is a review, not a refusal. |
| "Make a test fail" | It must fail on an assertion or the reported exception | An import or syntax error proves nothing about the bug. |
| 40 tool calls per run | Dollars and wall time as the main caps; 120 tool calls per attempt | Current agents use 100 to 350 steps; 40 would make "out of budget" the main failure. |
| Network off, non-root, limits | Also: all capabilities dropped, no-new-privileges, read-only root, no swap, and history replaced by one snapshot commit | Each closes a documented escape or shortcut. |
| Every tool over MCP | The sandbox tools are MCP; `submit` and `give_up` are the runner's own | They are signals to the runner, not actions in the sandbox, and the runner decides the outcome. |
| Tools declare read-only | Declared as MCP annotations, enforced by the runner | The MCP spec says clients must treat annotations as untrusted hints. |
| The issue's title, body and comments reach the agent | Comments reach it only from people GitHub marks `OWNER`, `MEMBER` or `COLLABORATOR`, and from the issue's author up to the moment the run was asked for; the title and body are the ones from that moment; the run log names the others and says why they were left out | Anyone who can see an issue can comment on it, which is how "Comment and Control" (April 2026) steered three vendors' agents and how "Clinejection" (February 2026) began. `MEMBER` means a member of the owning organisation, which usually, not always, means write access. |
| Pull request | Draft pull request; no Workflows permission; comment trigger needs write access; issue text stripped of hidden content; model text shown only as plain text | An agent's code reaches CI with secrets once a PR opens, and its own words can carry an injected payload. |
| One model | Anthropic, OpenAI, Gemini and OpenRouter behind one interface | Requested for this build; results name the provider and model. |
| Success includes "PRs merged without changes" | Dropped | On the author's own repositories it would be self-graded. |
| Run store keeps a result summary per step | Full arguments, results, tokens and cost per step, exportable as JSON Lines | A trajectory a reviewer can audit. |
| — | A run viewer, drawn as an engineering change sheet | The evidence should be the first thing a reviewer sees. |
| Starting from a label, a comment, or the command line | Also from the web app's New run form: the bundled demo, or a local repository from an allowlist given when the server starts | Requested so the main job can be done without a terminal. The browser picks from lists the server built; it never sends a path, a script or a command. |
| One Docker container per run | Docker by default; the web app also offers a local sandbox, labelled as isolating nothing, whose agent works on a scratch copy and whose verdict is replayed in a fresh copy | The safe default container has no Docker socket, and the demo should still run there end to end. |
| Run store: runs and steps | The run is stored from the first second, before the image builds, with its setup as steps in zone A (the issue as the model saw it, the image, the baseline) and the exact verified patch | So a run is visible while its image builds, and the trajectory holds the prompt text the model was given. |
| A label starts a run | A label starts a run unless an open pull request already references the issue or someone else is assigned; then the issue gets a comment and the run is recorded as not started | Duplicates were the second-largest reason agent pull requests went unmerged (23% of 600 in Ehsani et al., 2026). |
| Limits end a run | A person can also stop a run from the viewer; it ends as "stopped" at its next step | A run started from a browser needs a way to be called off. |
| A GitHub App and its webhook server, holding the only credential | Also a GitHub Action in the user's own repository: their runner, their Anthropic key as a repository secret, and the workflow's own token with three permissions; one branch `issue-to-pr/issue-N` per issue | People can use it on their own code with no server of ours and no key but their own. The token is the workflow's, for that run only, and the key goes only to Anthropic. |
| A cost ceiling set per repository | In the Action, a cap per run (default $0.50) that the run stops before passing: the spend so far plus the last call's cost | The money is the user's, and a cap checked only after spending can pass it by a whole call. |
| Claude Opus 5.5 by default | The Action defaults to Claude Haiku 5.5 at high effort; Sonnet 5.5 and Opus 5.5 are a choice in the workflow | The person trying it pays, and Haiku 5.5 costs a fortieth of Opus 5.5 per token. |
| One model, called from the runner | Also the user's own coding CLI as the engine (`claude-cli`, `codex-cli`), run unmodified and headless with its built-in tools off and only issue-to-pr's tools, through a gateway MCP server that relays to the runner | People already pay for these tools and ask to use them ([claude-code-action#4](https://github.com/anthropics/claude-code-action/issues/4)). The sandbox, the verdict and the record stay with the runner, so the engine cannot weaken them. |
| The verdict is in the pull request as text | Also as a machine-readable record (commits, the change's hash, commands, results) that `issue-to-pr verify` re-runs on a clean checkout | A reviewer can repeat the check instead of trusting it; an edited record or a later commit shows up as a difference. |
| Runs are one-shot | A maintainer's `/agent revise`, a review requesting changes, or a CI failure on its own pull request (once) starts a revision, verified again on the whole change | Revised agent pull requests succeed far more often (86.2% against 55.1% in dotnet/runtime). |
| A webhook server, or the Action, starts runs | Also `issue-to-pr watch` on the user's own machine: polls labelled issues, one run at a time, with a state file so a restart never runs a label twice | The user's own installed CLI and sign-in live on their machine, and a ChatGPT sign-in is only for local runs. |
| — | A GitHub Pages site: its front door is the live install page for the GitHub Action, and behind it static replay pages of recorded runs, built from `replay/data/` by the viewer's own templates | No server of ours runs the agent for strangers: the build server is temporary and the project runs code. The live form is the Action, on the visitor's own runner and key; the replays show real runs with nothing to keep running. |

## Status

| Stage | What | State |
|---|---|---|
| 1 | The three MCP servers, with their own tests | done |
| 2 | The loop for one issue, from the command line | done; tested with a scripted model |
| 3 | The sandbox: image, network off, limits | done; a hostile issue reaches nothing |
| 4 | Baseline, reproduce-first and the diff rules | done; a run with no failing test opens no pull request |
| 5 | The GitHub App, and the GitHub Action | done against a fake GitHub (and, for the Action, a fake Anthropic); the live check needs a test repository |
| 6 | Scoring | harness done; first measured run of 5 issues with Claude Opus 5.5 in [RESULTS.md](RESULTS.md#2026-11-27-the-first-real-issues-with-claude-opus-55); the 50-task run and its control are still to do |
| 7 | The run viewer | done |
| 8 | The web app: start, follow and stop runs from the browser; Docker image | done; the main job works from the UI with the stand-in and both sandboxes |
| 9 | [The problem](#the-problem): test edits held for review, trusted comments only, the issue as it was when the run was asked for, the duplicate check, the repository's own checks, the import check, a blinded review sample | done; tested with the stand-in and with GitHub responses recorded from its REST API |
| 10 | The market-gap round, [gap by gap with its evidence](docs/market-gaps.md): your own CLI as the engine, local mode, the agent-readiness check, the cost and plan-usage guard, revisions, the re-runnable verdict, the MCP server and Claude Code plugin, a model you run yourself | done; each tested with fakes (fake CLIs, a fake GitHub, a fake model server). Not run against the real `claude` or `codex`, and the live GitHub check still needs a test repository |

What is left needs budget, people or approval: the 50-task benchmark and its control, the blinded review by people, and the live GitHub check. [RESULTS.md](RESULTS.md) says exactly what has and has not been measured.
