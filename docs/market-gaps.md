# Market gaps closed, and what is still open

On 2026-12-01 the research in `research_notes/Market gaps for the seven agents/issue_to_pr.md` found
one opening no product covers: **your own coding CLI or subscription, on your own runner or laptop,
with an independent, re-runnable test verdict.** Each competitor has one or two of these (vendor
actions take only their own plan; local daemons such as Cyrus, brrr or scale have no independent
verdict; GitHub's gh-aw supports no subscription login). This file lists each gap issue-to-pr now
closes, the evidence that people want it, and what is still open. Every claim about issue-to-pr
links to the test that proves it.

## 1. Use the coding CLI you already pay for

**Evidence.** "I just puchased the Max plan assuming that I'd be able to run my Claude Code through
GitHub - but I don't want to spend 200 $ **plus** API costs???"
([anthropics/claude-code-action#4](https://github.com/anthropics/claude-code-action/issues/4), 29
comments, 79 reactions). "Users who already pay for Codex through ChatGPT plans may not want
separate API billing" ([openai/codex-action#92](https://github.com/openai/codex-action/issues/92)).
gh-aw: "A Claude subscription OAuth login is not supported"
([Claude engine](https://github.github.com/gh-aw/engines/claude/)), "ChatGPT subscription login is
not supported" ([Codex engine](https://github.github.com/gh-aw/engines/codex/)). The incumbent's
subscription path fails in ways people report: a setup token "rejected with 401 in the action",
reported as `subtype: "success"` with `is_error: true`, and "a 429, not a 401"
([#1614](https://github.com/anthropics/claude-code-action/issues/1614)); one user was billed
$1,800+ in two days because an API key beside a Max plan wins under `-p`
([anthropics/claude-code#37686](https://github.com/anthropics/claude-code/issues/37686)).

**What issue-to-pr does now.** `engine: claude-cli` and `engine: codex-cli`, in the Action and on
the command line: the official, unmodified CLI runs headless with its built-in tools off, acting
only through issue-to-pr's sandboxed MCP tools; the verdict is the runner's own; the run says which
way it bills before it starts; a built-in tool use stops the run; 401, 429, usage limits and no
credit are told apart in plain sentences. README: [Use it with your own AI tool](../README.md#use-it-with-your-own-ai-tool).
Proof: [tests/test_engines.py](../tests/test_engines.py) (fake CLIs that print the documented event
formats: the allowlist passed, built-in tool use stopped, the same verdict from all three engines,
billing sentences, failures as sentences, no credential recorded),
[tests/test_action_engines.py](../tests/test_action_engines.py) (the Action with each engine, the
token found nowhere, the install step).

**Still open.** Not run against the real CLIs (this machine's CLIs belong to another account and
must not run here; the formats come from the vendors' documentation of 2026-12-01). opencode and
aider engines, and a Google engine (not shipped: Google's Gemini CLI terms forbid third-party use of
its sign-in). Whether Anthropic considers an open-source tool that spawns the user's own `claude -p`
to be "offering … rate limits for their products" is not settled by its text; issue-to-pr runs the
unmodified binary for its own user with that user's own credential and never handles a login. For
`codex-cli` on an API key the dollar cap is checked only after the CLI's turn (Codex has no budget
flag); the time and tool-call limits still apply.

## 2. Run it on my laptop or my own server, against my repository

**Evidence.** Dozens of hobby daemons poll issues and drive a local `claude` or `codex` (scale, baton,
brrr, gh-worker, QuadWork, OpenAg; search excerpts in the research notes). "Optio" reached 88 points
on [Hacker News](https://hn.svelte.dev/item/47520220), where commenters said Kubernetes as a
requirement "is a non-starter", "this uses up lots of tokens on retries", and "LLMs literally disable
or remove tests in order to pass". OpenAI recommends "a self-hosted GitHub Actions runner with a
persistent `CODEX_HOME`" for plan-based automation ([OpenAI](https://learn.chatgpt.com/docs/auth/ci-cd-auth)).
The vendors' self-hosted modes are tied to their own billing or enterprise plans, and none checks
the result independently.

**What issue-to-pr does now.** `issue-to-pr watch OWNER/REPO` and `issue-to-pr run <issue URL>`:
the Action's own code on your machine, with your own CLI and sign-in and your `gh` sign-in, one run
at a time, a state file so a restart never runs a label twice, a lock against a second watcher, and
Ctrl-C that stops a run at its next step and tells the issue. No Kubernetes; the test-tampering
rules and the independent verdict are the same as in the Action. README:
[Local mode](../README.md#local-mode-watch-a-repository-from-your-own-machine). Proof:
[tests/test_watch.py](../tests/test_watch.py).

**Still open.** Polling, not webhooks (a label waits up to one interval). The issue's body is read
when the watcher picks it up, so an edit made between the label and the next poll is used; the
Action reads it from the label event itself. GitHub only; no Linear or GitLab source.

## 3. Is the issue ready for an agent? Checked before anything is spent

**Evidence.** Issue clarity predicts merges: in 3,180 Copilot pull requests, well-scoped issues
merged about 16% more, self-contained ones about 17%, and ones with "clear expected and edge
behaviors" about 11%; issues depending on external configuration, environments or APIs merged less;
"Low-quality issues also waste human effort, as reviewers must analyze large, misaligned code
changes that are rejected" ([Sayagh, arXiv 2512.21426](https://arxiv.org/abs/2512.21426)).
gh-aw's auto-triage labels issues but does not gate a fixer; no major issue-to-PR agent refuses or
scores an issue before spending in the sources found.

**What issue-to-pr does now.** A rule-based score (no model) on reproduction, expected versus actual,
code named and found in the repository, tests, scope and self-containment, before the start comment
or any model call; a comment listing exactly what is missing when it is not ready; `/agent go` from
a maintainer or the `<label>:go` label to run anyway. README:
[Agent-readiness](../README.md#is-the-issue-ready-for-an-agent-checked-before-anything-is-spent).
Proof: [tests/test_readiness.py](../tests/test_readiness.py).

**Still open.** The weights are a judgement from the paper's findings, not fitted: whether the score
predicts merges on issue-to-pr's own runs is not measured yet. English keywords only. A cheap-model
second opinion, as the notes suggest, is not built.

## 4. A cost and plan-usage guard

**Evidence.** A `claude -p --max-budget-usd 0.01` run returned `total_cost_usd` of about $0.084, about
8x the cap ([linuxjedi.co.uk, 2026-04-18](https://linuxjedi.co.uk/when-the-docs-fall-short-investigating-claude-codes-budget-cap/));
claude-code-action documents only `--max-turns`, timeouts and concurrency for cost control
([Claude Code docs](https://code.claude.com/docs/en/github-actions)) and gh-aw's Claude engine has "no
max-turns or budget controls" ([gh-aw](https://github.github.com/gh-aw/engines/claude/)); a 401 and a
429 that look alike ([#1614](https://github.com/anthropics/claude-code-action/issues/1614)); bans after
automated loops on plans ([#641](https://github.com/anthropics/claude-code-action/issues/641)).

**What issue-to-pr does now.** A monthly dollar cap for API billing that lowers each run's cap to what
is left; a daily run cap for plan billing; a record kept in the repository's own comments (Action) or a
local file (watch); plain sentences for 401, 429, usage limits and no credit from each CLI; and a
watcher that pauses after a usage limit or rate limit instead of running through its queue. README:
[Cost and plan-usage guard](../README.md#cost-and-plan-usage-guard). Proof:
[tests/test_guard.py](../tests/test_guard.py), [tests/test_engines.py](../tests/test_engines.py).

**Still open.** Runs started at the same moment do not see each other's spend. The record is per
repository in the Action (a key shared by several repositories has a cap in each). Plan usage is
counted in runs, not in the plan's own units, which the CLIs do not report.

## 5. Revising after review, and after a CI failure, with the verdict re-run

**Evidence.** dotnet/runtime: agent pull requests a person also pushed to succeeded 86.2% of the time
against 55.1% without ([Toub, .NET Blog, 2026-03-23](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)).
Copilot iterates when a person asks ([changelog](https://github.blog/changelog/2026-03-24-ask-copilot-to-make-changes-to-any-pull-request/));
claude-code-action answers `@claude`; neither re-verifies independently. HN on Optio: agents are
"terrible at recognizing when they're going in circles" and "this uses up lots of tokens on retries"
([HN](https://hn.svelte.dev/item/47520220)); bans followed automated review loops
([#641](https://github.com/anthropics/claude-code-action/issues/641)).

**What issue-to-pr does now.** `/agent revise` and reviews requesting changes from maintainers, and one
automatic retry when CI fails on its pull request; each revision re-runs the full verdict on the whole
change from the base and pushes one non-forced commit; loop guards on who can ask, bots and its own
comments, revisions a pull request, and one CI retry ever. README:
[Revising its own pull request](../README.md#revising-its-own-pull-request-agent-revise-reviews-and-one-ci-retry).
Proof: [tests/test_revise.py](../tests/test_revise.py).

**Still open.** Not in watch mode (it polls labels only). The CI retry needs CI to run on the pull
request, which GitHub does not start for a pull request the workflow's token opened; a GitHub App
token would. Reviews are read in full each time, not only since the last revision.

## 6. A re-runnable, recorded verdict

**Evidence.** "Nearly half trust its output only when they can easily verify the output" (Stack
Overflow 2026, as reported by [IT Brief](https://itbrief.com.au/story/stack-overflow-survey-shows-developers-trust-ai-with-caveats));
Linear's agent "can capture screenshots or recordings, which appear alongside the diff in review"
([Linear](https://linear.app/docs/linear-cloud-coding-agent)); agent pull requests in dotnet/runtime
claimed "2x" speed-ups without benchmarks ([Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)).
No product in the sources ships a test certificate a reviewer can re-run.

**What issue-to-pr does now.** Every pull request and revision ends with a machine-readable record
(base and head commits, the change's SHA-256, commands, results), also in the artifact as
`verdict.json`; `issue-to-pr verify <PR URL>` re-runs it on a clean checkout in a fresh sandbox and
compares line by line; `verify --branch` checks any branch. README:
[Re-run the verdict yourself](../README.md#re-run-the-verdict-yourself-issue-to-pr-verify). Proof:
[tests/test_verify.py](../tests/test_verify.py).

**Still open.** The record is not signed. GitHub's artifact attestations
(`actions/attest-build-provenance`) would sign `verdict.json`, but need `id-token: write` and
`attestations: write` in the user's workflow, which issue-to-pr does not ask for by default.

## 7. Check your own branch from your own agent, and flag risky new code

**Evidence.** MCP lets the user's own client run the model on the user's own plan, and is "the cleanest
'bring your own AI' route" (research notes, section 3); MCP sampling is deprecated in the 2026-07-28
specification ([changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)) and
Claude Code never shipped it ([anthropics/claude-code#1785](https://github.com/anthropics/claude-code/issues/1785),
195 reactions). For flags: claude-code-action's sanitizer had open bypasses
([#1763](https://github.com/anthropics/claude-code-action/issues/1763),
[#1779](https://github.com/anthropics/claude-code-action/issues/1779)); gh-aw runs a threat-detection
job ([gh-aw](https://github.github.com/gh-aw/reference/threat-detection/)).

**What issue-to-pr does now.** `issue-to-pr-mcp` (stdio, runnable with `uvx`) with `triage_issue`,
`verify_branch` and `verify_pull_request`, honest annotations and untrusted content marked; a Claude
Code plugin and marketplace (`/plugin marketplace add gb369rtl/issue-to-pr`); configuration for Codex,
Cursor, Gemini and Antigravity CLI. Deterministic review flags in the verdict and a caution box at the
top of the pull request for added lines that run commands, evaluate code, load pickles or open
network connections. README:
[Inside your own coding agent](../README.md#inside-your-own-coding-agent-mcp-server-and-claude-code-plugin).
Proof: [tests/test_mcp_server.py](../tests/test_mcp_server.py), [tests/test_flags.py](../tests/test_flags.py).

**Still open.** `claude plugin validate .` passed on the marketplace manifest (2026-12-05, the one run
allowed on this build machine); `claude plugin validate ./plugin`, for the plugin's own files, has not been
run, and the files are checked against the documented schema in the tests meanwhile. The flags read added
lines only, by pattern, not a full static security scan. No Streamable HTTP transport.

## 8. A model you run yourself

**Evidence.** Requests for local models are a steady stream apart from subscription reuse, driven by privacy
and cost: "local LLMs via Ollama" has 82 reactions
([paperclipai/paperclip#187](https://github.com/paperclipai/paperclip/issues/187)), and GitHub search finds
1,802 issues titled "ollama" plus "support" since June 2025 (counts include bug reports; research notes,
2026-12-01). Ollama, LM Studio, llama.cpp and vLLM all serve an OpenAI-compatible API
([Ollama](https://docs.ollama.com/api/openai-compatibility)). The caution is just as clear: practitioners say a
35B local model "gets into loops quite often, and surprisingly often gets the edit tool call wrong"
([Ask HN, June 2026](https://news.ycombinator.com/item?id=48542100)), and Ollama's documentation says agents and
coding tools "should be set to at least 64000 tokens" of context
([Ollama](https://docs.ollama.com/context-length)). The research notes conclude that long multi-step coding, which
is issue-to-pr's whole job, is where local models fit worst, so they should be labelled experimental.

**What issue-to-pr does now.** `--model local:<name>` and `--model compat:<id>` on the command line, and a
**Local model** (and **OpenAI-compatible endpoint**) choice in the web app when `LOCAL_LLM_BASE_URL`
(`COMPAT_LLM_BASE_URL`) is set or `LLM_MODEL` names one. The address comes from the environment only; the form
takes a model name. Before anything is built the run asks the server for its models and, if none answers or the
model is missing, ends as an error with a plain sentence ("No local model server at ... Start one", "... has
no model ... With Ollama, run `ollama pull ...`"). A run on a local model says **"local model, no API cost"**
where a price would be (the run sheet, the register, the draft pull request, the command line), never "$0.00",
and its running total stays "local" instead of turning into "mixed". The verdict is unchanged, so a weak model
ends as a run that did not pass, not as a bad pull request. README:
[A model you run yourself](../README.md#a-model-you-run-yourself-local-and-compat-experimental). Proof:
[tests/test_local_model.py](../tests/test_local_model.py) (a real run on the bundled demo against a fake
OpenAI-compatible server: offered only when asked for, only a model name taken from the form, a missing server
or model said before a sandbox is built, the label on every page, the command line, no real key sent),
[tests/test_llm_local.py](../tests/test_llm_local.py) (the provider itself).

**Still open.** How often any local model passes the verdict on issue-to-pr's tasks has not been measured. Not in
the GitHub Action or `watch`, which run Anthropic's API or a CLI engine. The server's context length is not
checked (the notes suggest warning below about 64,000 tokens). Claude Code and Codex pointed at a local server
through their own configuration (an unmodified `claude` with `ANTHROPIC_BASE_URL` set) was not built as an engine.
