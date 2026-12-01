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
