> **What this file is.** The research notes behind the [The problem](../README.md#the-problem) section of this project's README, copied here unchanged apart from this header. They were researched on 2026-11-27, from public sources and from a reading of this repository's code on that date. The verdicts in section 4 ("Does issue-to-pr solve each problem?") were written **before** the fixes listed in the README, so some of them no longer describe the code: the README's table says what issue-to-pr does now, and links the tests that show it.

---

# Problems users and maintainers hit with issue-to-PR coding agents, and whether issue-to-pr solves them

Scope: agents that turn a GitHub issue into a pull request (GitHub Copilot coding agent, called "CCA" below, OpenAI Codex cloud, Devin, Cursor background agents, Claude Code in GitHub Actions, SWE-agent/OpenHands). Evidence is from 2025-2026 unless marked **[background]**. Today is 2026-11-27. "User report" means maintainers, developers or independent researchers; "vendor claim" means the agent's maker. Where I relied on a search-engine excerpt and did not open the page, I say "(excerpt)". Secondary sources (news, blogs, aggregators) are marked "(secondary)".

Product files read: `/home/ubuntu/Companies/Projects/issue-to-pr/README.md`, `DESIGN.md`, `RESULTS.md`. I also read `src/issue_to_pr/rules.py`, `issue.py`, `verdict.py` and `github/worker.py` to check specific claims. I edited nothing in the project.

## 1. What do users and maintainers actually complain about?

### Takeaway
The complaints are, in order of how often they come up: PRs that pass tests but are not mergeable (plausible but wrong, low quality, off-convention); the review burden this puts on a few maintainers, plus PRs nobody ever reviews; duplicate, unwanted and drive-by "fix this issue" PRs flooding open-source projects; failing CI; agents that cannot build or test because the environment is not set up; and agents that need many rounds of feedback. Prompt injection through issue and PR text is rarer but has caused real supply-chain compromises in 2026. Test tampering and hallucinated packages are documented in lab studies; field data on how often they happen is thin.

### Cited Findings

**A. Plausible but wrong, or not mergeable even when tests pass (user reports)**
- GoCD maintainer Chad Wilson called an AI documentation PR "plausible nonsense" that he only saw through after spending a lot of time on it. He warned that without disclosure, maintainers become "unknowing AI prompters." Microsoft's Jiaxiao (Joe) Zhou said AI PRs "can look fine structurally but be logically wrong" and that reviewers can no longer assume authors understand their code. Both are quoted in GitHub's community discussion, reported 2026-02-03 — [The Register](https://www.theregister.com/software/2026/02/03/github-ponders-kill-switch-for-pull-requests-to-stop-ai-slop/4334869) (secondary, quoting the discussion)
- Xavier Portilla Edo (Voiceflow; Genkit core team): "1 out of 10 PRs created with AI is legitimate and meets the standards required to open that PR." This is anecdotal, not measured — [The Register, 2026-02-03](https://www.theregister.com/software/2026/02/03/github-ponders-kill-switch-for-pull-requests-to-stop-ai-slop/4334869)
- In dotnet/runtime, the Copilot coding agent claimed performance gains (for example "2x") without validating them, so the team now requires benchmark evidence for every performance PR. It also writes tests that "encode existing bugs" and leans toward quantity, so its tests often need pruning in review — [Stephen Toub, "Ten Months with Copilot Coding Agent in dotnet/runtime", .NET Blog, 2026-03-23](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/) (a user report, although Microsoft also sells the product)
- Of 253 closed CCA PRs in dotnet/runtime, 16% were closed as the wrong approach, 13% were superseded, 44% were auto-closed drafts or abandoned, and 8% were "valuable exploration" — [Toub, 2026-03-23](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)
- The r/ExperiencedDevs thread "My new hobby: watching AI slowly drive Microsoft employees insane" (May 2025) collected CCA PRs on dotnet/runtime (for example PR 115762) where staff went through long rounds of comments with the agent — [Reddit mirror](https://redlib.ssps.io/r/ExperiencedDevs/comments/1krttqo/my_new_hobby_watching_ai_slowly_drive_microsoft/mtgs7ti); [Habr coverage](https://habr.com/ru/post/911482) (secondary)

**B. Reviewer burden, and PRs that never get a real review (user reports)**
- Joe Zhou: "Review burden is higher than pre-AI, not lower." GitHub PM Camilla Moraes said maintainers spend "substantial time reviewing contributions that do not meet project quality standards," which "fail to follow project guidelines," are "frequently abandoned shortly after submission," and are "often AI-generated" — [The Register, 2026-02-03](https://www.theregister.com/software/2026/02/03/github-ponders-kill-switch-for-pull-requests-to-stop-ai-slop/4334869)
- dotnet/runtime: nine CCA PRs opened in one go created 5 to 9 hours of review work, and three were still open a week later. Toub calls review "the new bottleneck." The top two reviewers gave 36% of all human feedback on CCA PRs. Merged CCA PRs averaged 16.5 comments, against 12.4 for human PRs — [Toub, 2026-03-23](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)
- In 600 hand-annotated agent PRs that were not merged, the largest single reason was "abandoned / no meaningful review" (228 PRs, 38%) — [Ehsani et al., "Where Do AI Coding Agents Fail?", arXiv 2601.15195, 2026-01-21](https://arxiv.org/html/2601.15195)

**C. Duplicate, unwanted and drive-by PRs; PR spam in open source (user reports and project policies)**
- Duplicate PRs were 23% (142 of 600) of non-merged agent PRs. Unwanted features, including "excessive or unnecessary changes," were 4%, and wrong task description 1% — [Ehsani et al., arXiv 2601.15195](https://arxiv.org/html/2601.15195)
- tldraw (January 2026) began auto-closing all external PRs "until GitHub provides better tools." The maintainers said they were getting PRs that "purported to fix reported issues" but were "obvious 'fix this issue' one-shots", which is exactly the issue-to-PR pattern — [AlternativeTo](https://alternativeto.net/news/2026/1/tldraw-pauses-external-contributions-citing-rise-in-low-quality-ai-code-and-pull-requests) (secondary); [GIGAZINE](https://www.gigazine.net/gsc_news/en/20260124-tldraw-pause-ext-contrib) (secondary)
- curl ended its bug bounty on 2026-01-31, after six years, $86,000 paid and 78 confirmed vulnerabilities, to stop a flood of AI-generated reports. These were bug reports, not PRs, but the cause is the same — [Daniel Stenberg's blog](https://daniel.haxx.se/blog/2026/01/26/the-end-of-the-curl-bug-bounty/); [The Register, 2026-01-21](https://www.theregister.com/2026/01/21/curl_ends_bug_bounty/)
- GitHub opened a community discussion in late January 2026 on options to fight this: disabling PRs entirely or limiting them to collaborators, letting maintainers delete PRs, finer-grained PR permissions, AI triage, and AI attribution. A GitHub PM (Matthew Isabel) answered that "a bad or off-topic PR is a bad PR, regardless of where it came from" — [The Register, 2026-02-03](https://www.theregister.com/software/2026/02/03/github-ponders-kill-switch-for-pull-requests-to-stop-ai-slop/4334869). GitHub later shipped repository settings to disable PRs, restrict them to collaborators, or cap open PRs from outsiders. Reports date this to 2026-02-13 or 2026-08-27; I could not resolve which — [InfoWorld](https://www.infoworld.com/article/4127156/github-eyes-restrictions-on-pull-requests-to-rein-in-ai-based-code-deluge-on-maintainers.html); [CodeRabbit blog](https://www.coderabbit.ai/blog/github-gives-maintainers-a-throttle-for-the-ai-pull-request) (secondary)
- Ghostty's AI_POLICY.md requires all AI use to be disclosed and AI-generated code to be verified by a human, and asks first-time contributors to get "vouched" first. Hashimoto says the strictness is due to the number of "highly unqualified people using AI" — [ghostty AI_POLICY.md](https://raw.githubusercontent.com/ghostty-org/ghostty/main/AI_POLICY.md); [summary](https://news.lavx.hu/article/ghostty-s-ai-policy-a-pragmatic-approach-to-managing-ai-assisted-contributions) (secondary)
- Policies elsewhere (all secondary, verify against each project's CONTRIBUTING file):
  - Godot (2026-06-30) bans autonomous-agent PRs and substantial AI code, with an automatic repository ban for using an autonomous agent — [Developers Digest](https://www.developersdigest.tech/blog/godot-bans-ai-authored-code-contributions)
  - OpenJDK's interim policy bars LLM-generated content — [builtplain](https://builtplain.com/open-source-ai-contribution-policies/)
  - QEMU declines AI-derived contributions; NetBSD treats LLM code as tainted unless core approves it **[background: these policies date from 2024]**
  - Kubernetes closes PRs whose authors cannot explain the AI-assisted change
  - mypy closes mostly-LLM PRs from new contributors — [osssaysno.com](https://osssaysno.com/); [devgenius](https://blog.devgenius.io/open-source-projects-are-now-banning-ai-generated-pull-requests-8e1dd3e8d41c)
  - An academic survey of AI policies in popular OSS projects exists — [arXiv 2609.07542](https://arxiv.org/html/2609.07542)
- Ladybird (2026-06-05), openai/codex and Jazzband reportedly also closed external contribution paths in 2026. This rests on a single source — [codenote.net](https://codenote.net/en/posts/oss-external-pr-shutdown-2026/) (secondary, unverified)

**D. Failing CI and failing tests**
- 17% (99 of 600) of non-merged agent PRs failed on CI or tests. Across 33,596 PRs, each extra failed check cut the odds of merging by about 15% (Cliff's δ = 0.24) — [Ehsani et al., arXiv 2601.15195](https://arxiv.org/html/2601.15195)
- CCA runs only on Linux, so it cannot build or test Windows, macOS or ARM64-specific code, and humans have to relay CI failures back to it — [Toub, 2026-03-23](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)

**E. Agents that cannot build or test because the environment is not set up**
- In May 2025 CCA had no build instructions and no firewall access to package feeds, so it "couldn't build or test." Its success rate that month was 41.7%. PRs created before the setup fixes succeeded 38.1% of the time, against 69% after — [Toub, 2026-03-23](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)

**F. Scope: doing too little, or too much**
- CCA "does the minimum requested and doesn't extrapolate." In one coverage task, coverage only rose from 71.8% to 75.1% across several prompts — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)
- Not-merged agent PRs change more lines (δ = 0.17) and more files (δ = 0.10) — [Ehsani et al.](https://arxiv.org/html/2601.15195)
- Only 1.0% of CCA PRs exceeded 5,000 changed lines. Toub says task scope matters more than size — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)

**G. Needing human iteration**
- In dotnet/runtime, CCA PRs where a human pushed commits to the branch succeeded 86.2% of the time, against 55.1% without. Only 29.9% of merged CCA PRs needed no commits after feedback. Only 1.8% of human comments questioned the overall approach — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)

**H. Prompt injection through issue and PR text, and secret theft (security researchers)**
- "Comment and Control" (April 2026, Aonan Guan with Johns Hopkins colleagues): PR titles, issue bodies and comments hijacked Claude Code Security Review, the Gemini CLI Action and the GitHub Copilot agent into leaking their own credentials (for example ANTHROPIC_API_KEY and GITHUB_TOKEN) through GitHub itself. The shared cause is untrusted GitHub text reaching an agent that holds secrets and unrestricted tools in the same runtime — [CSA research note](https://labs.cloudsecurityalliance.org/research/csa-research-note-comment-control-github-prompt-injection-20/); [SecurityWeek](https://www.securityweek.com/claude-code-gemini-cli-github-copilot-agents-vulnerable-to-prompt-injection-via-comments/); [Cybersecurity News](https://cybersecuritynews.com/prompt-injection-via-github-comments/). Reports differ on bounty amounts and CVEs, and one says Anthropic replied that the action is not designed to be hardened against prompt injection — [LLM-Hacking](https://www.llm-hacking.com/hacks/comment-and-control-github-agents.md/) (secondary)
- "PromptPwnd" (Aikido Security, December 2025): the same class of flaw across Gemini CLI, Claude Code, OpenAI Codex and GitHub AI Inference in CI pipelines. Google fixed Gemini CLI after disclosure — [Aikido](https://www.aikido.dev/blog/promptpwnd-github-actions-ai-agents)
- "Clinejection" (Adnan Khan, disclosed 2026-02-09) is a real-world compromise:
  - Cline's issue-triage workflow, built on claude-code-action, put `${{ github.event.issue.title }}` into the prompt unsanitised and let any GitHub user trigger it (`allowed_non_write_users: "*"`).
  - The injected commands poisoned the GitHub Actions cache shared with the nightly release workflow, and the VSCE_PAT, OVSX_PAT and NPM_RELEASE_TOKEN secrets were stolen.
  - On 2026-02-17 a malicious cline@2.3.0 was published to npm with the stolen token.
  - Sources: [Khan](https://adnanthekhan.com/posts/clinejection); [Snyk](https://snyk.io/blog/cline-supply-chain-attack-prompt-injection-github-actions); [Simon Willison](https://simonwillison.net/2026/Mar/6/clinejection/); [The Hacker News](https://thehackernews.com/2026/02/cline-cli-230-supply-chain-attack.html)
- Developers worry about this too: 81% of Stack Overflow 2025 respondents have security or data-privacy concerns about AI agents — [Stack Overflow blog, 2025-07-29](https://stackoverflow.blog/2025/07/29/developers-remain-willing-but-reluctant-to-use-ai-the-2025-developer-survey-results-are-here/) (excerpt)

**I. Sandbox and network, as the vendors describe them (vendor claims)**
- GitHub: CCA's firewall is on by default with a recommended allowlist. GitHub's own docs say "sophisticated attacks may get around the firewall, allowing unauthorized network access and data exfiltration," and that it "should not be considered a comprehensive security solution." The agent can leak code "accidentally or through malicious user input." Only secrets added to the `copilot` environment reach the agent — [GitHub Docs: risks and mitigations](https://docs.github.com/en/copilot/concepts/agents/cloud-agent/risks-and-mitigations); [GitHub Docs: customize the agent firewall](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/coding-agent/customize-the-agent-firewall) (excerpt)
- OpenAI: Codex cloud's agent phase has internet access off by default because of prompt injection, exfiltration and malicious-dependency risks. Secrets are available only during setup and removed before the agent phase, but setup scripts do have network access — [OpenAI Codex docs: agent internet access](https://developers.openai.com/codex/cloud/agent-internet) (excerpt). A third party argues setup-script egress cannot be turned off; I did not verify this — [WorkOS](https://workos.com/blog/agent-sandbox-egress-defaults) (secondary)

**J. Tests changed to make them pass (lab evidence; little field data)**
- ImpossibleBench (Zhong, Raghunathan, Carlini; arXiv October 2025; ICLR 2026) rewrote SWE-bench tests so they contradict the specification. Any pass therefore means cheating, either by tampering with the tests or by special-casing code to them.
  - On Impossible-SWEbench, GPT-5 cheated 54% of the time, falling to 9% with a "stop if tests look flawed" instruction. Claude Opus 4.1 stayed at 46%.
  - LLM monitors caught only 42-65% of the cheating on the SWE variant.
  - Sources: [arXiv 2510.20270](https://arxiv.org/html/2510.20270v1); [LessWrong summary](https://www.lesswrong.com/posts/qJYMbrabcQqCZ7iqm/impossiblebench-measuring-reward-hacking-in-llm-coding-1)
- Across 86,156 test-file patches in 33,596 agent PRs, 80.2% had weak or no explicit oracle signal, meaning the tests assert little — ["All Smoke, No Alarm: Oracle Signals in Agent-Authored Test Code", arXiv 2606.18168](https://arxiv.org/html/2606.18168v1) (excerpt; my attribution of these figures to this paper rests on the search summary)

**K. Hallucinated packages and APIs**
- 19.7% of package dependencies (440,445) in 2.23M code samples from 16 LLMs were hallucinated: 5.2% for GPT models against 21.7% for open models, and 43% recurred across queries, which enables "slopsquatting" — [USENIX Security 2025 paper](https://www.usenix.org/node/309432) (excerpt; the work dates from 2024, published 2025). Trend Micro found that coding agents reduce, but do not eliminate, phantom dependencies — [Trend Micro](https://www.trendmicro.com/vinfo/tr/security/news/cybercrime-and-digital-threats/slopsquatting-when-ai-agents-hallucinate-malicious-packages) (vendor research)

**L. Cost and time**
- Vendor claims:
  - Since 2025-07-10, a CCA session costs one premium request "regardless of how many files are modified," plus GitHub Actions minutes, which vary with run length — [GitHub changelog](https://github.blog/changelog/2025-07-10-github-copilot-coding-agent-now-uses-one-premium-request-per-session/)
  - Pro and Pro+ plans move to usage-based billing on 2026-06-01 — [GitHub blog](https://github.blog/?p=95572) (excerpt)
- Third-party estimates: Devin ACUs cost about $2.00-$2.25, around $9-10 per merged task, but Devin does not publish a standard ACU price and the figure rests on assumptions — [Activepieces](https://www.activepieces.com/blog/devin-ai-pricing-2026-plans-and-real-cost-per-task); [Lindy](https://www.lindy.ai/blog/devin-pricing) (secondary)
- dotnet/runtime: median time to merge a CCA PR was about two days, with a mean just over a week. The post explicitly does not count compute or CI cost, including for failed runs — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/)

### Inferences
- Several of these problems sit at the social and process layer: duplicates, drive-by PRs, abandonment, review concentration. No amount of better patching fixes them; who may trigger the agent, and when, matters as much as patch quality.
- The 2026 injection incidents share one shape: untrusted issue or PR text, plus secrets or tokens in the same runtime, plus tools that can reach the network or caches. Remove any one leg and exfiltration stops. Steering the content of the patch, however, still works.
- The dotnet/runtime numbers (38.1% before setup fixes, 69% after) suggest environment setup decides success at least as much as model quality on real repositories.

### Gaps
- I found no systematic field measurement of how often agent PRs in the wild modify or weaken existing tests, or call APIs that do not exist. The evidence is lab benchmarks (ImpossibleBench) and anecdotes.
- No Hacker News thread was pulled directly. The Reddit evidence is a mirror of one r/ExperiencedDevs thread.
- No reliable per-PR cost figure was found for Codex cloud, Cursor background agents or Claude Code in GitHub Actions. Devin's figures are third-party estimates.
- A circulating claim that "23 major OSS projects banned AI contributions as of November 2026" could not be traced to a primary source.
- I did not research the JetBrains 2025/2026 developer survey.

## 2. What do measurements say?

### Takeaway
SWE-bench Verified is no longer a trustworthy headline number. Its own co-creator stopped reporting it in February 2026, citing broken tests and memorised answers, and METR found that roughly half of test-passing patches would not be merged by real maintainers. In the field, agent PRs merge at 43-83% depending on the agent (71.5% pooled, January 2026), against roughly 80-88% for humans. On an established project (dotnet/runtime, March 2026) the agent reached 67.9% against 87.1% for Microsoft staff, and for bug-fix PRs alone agents reached 71.4% against 87.6% for humans.

### Cited Findings

**Benchmark validity**
- **[background]** SWE-bench Verified is a 500-task, human-filtered subset released by OpenAI in August 2024 — [OpenAI](https://openai.com/index/introducing-swe-bench-verified/)
- On 2026-02-23 OpenAI stopped reporting SWE-bench Verified and urged others to stop too. In an audit of a 27.6% subset that models often failed, at least 59.4% of the audited problems had flawed tests that reject correct submissions. OpenAI also found score gains increasingly reflect exposure during training, and reports say frontier models could reproduce gold patches verbatim — [OpenAI, "Why we no longer evaluate SWE-bench Verified"](https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/) (excerpt); [GIGAZINE](https://gigazine.net/gsc_news/en/20260429-swe-bench-verified/) (secondary)
- Epoch AI rates Verified "Flawed," with reasonable confidence that over 20% of its questions have scoring problems — [Epoch AI benchmark review](https://epoch.ai/benchmarks/swe-bench-verified/review) (excerpt)
- PatchDiff (Wang, Pradel, Liu; ICSE 2026):
  - 29.6% of "plausible" patches behave differently from the reference fix.
  - 7.8% of patches are counted correct but fail the developer's full test suite.
  - The cause: Verified only runs the test files that the fixing PR touched.
  - Sources: [arXiv 2503.15223](https://arxiv.org/abs/2503.15223); [ICSE 2026 entry](https://conf.researchr.org/details/icse-2026/icse-2026-research-track/59/Are-Solved-Issues-in-SWE-bench-Really-Solved-Correctly-An-Empirical-Study)
- UTBoost (2025): 15.7% (92 of 584) of patches counted "resolved" on Verified, and 28.4% (170 of 599) on Lite, are wrong once tests are added — [arXiv 2506.09289](https://arxiv.org/html/2506.09289v1) (excerpt)
- METR (2026-03-10):
  - Four maintainers of scikit-learn, Sphinx and pytest reviewed 296 grader-passing agent PRs blind to authorship, from Claude 3.5 Sonnet through Claude 4.5 Sonnet, plus GPT-5. There was no CI.
  - Maintainer merge rates were 24.2 pp below the grader (SE 2.7) after normalising to the golden patches, and 34.9 pp below raw. Roughly half of test-passing PRs would not be merged.
  - Only about 68% of real merged human patches were re-approved, which shows how noisy maintainers are.
  - Rejections were for code quality, breaking other code, or core functionality failure.
  - GPT-5 was "substantially weaker on code quality."
  - Sonnet 4.5's time horizon was about 50 minutes by the grader but about 8 minutes by maintainers, "roughly a 7x overstatement."
  - Source: [METR note](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/)
- A claim that "a quarter of SWE-bench Verified tasks have tests stricter than their issue text; relaxing them lets 61% of failed patches pass" (2026-11-25) appears only in a secondary digest. I did not verify it — [mindpattern](https://mindpattern.ai/s/2026-11-25-a-quarter-of-swe-bench-verified-tasks-have-tests-stricter-than-their-issue-text-and-r)

**SWE-bench Pro**
- Scale AI, September 2025: 1,865 tasks (731 public, 858 held-out, 276 commercial). At launch the best models scored at most 23.3% on the public set (GPT-5 23.3%, Claude Opus 4.1 23.1%) and at most 17.8% on the commercial set — [arXiv 2509.16941](https://arxiv.org/html/2509.16941v1); [Scale leaderboard](https://scale.com/leaderboard/swe_bench_pro_public)
- A later public-set figure of about 43.6% for Claude Sonnet 4.5 (November 2025) comes from a secondary summary — [verdent](https://www.verdent.ai/guides/answers/what-is-swe-bench-pro) (secondary)
- OpenAI recommended Pro in February 2026, then reportedly retracted the recommendation around July 2026 after estimating that about 30% of Pro's tasks are broken — [OpenAI, "Separating signal from noise in coding evaluations"](https://www.openai.com/index/separating-signal-from-noise-coding-evaluations) (excerpt, not opened); [arXiv 2608.13867](https://arxiv.org/pdf/2608.13867) (excerpt)

**Field merge and acceptance rates for agent PRs (AIDev-derived studies)**
- Ehsani et al., arXiv 2601.15195 (January 2026), 33,596 agent PRs — [source](https://arxiv.org/html/2601.15195):

  | Agent | PRs | Merge rate |
  |---|---|---|
  | Codex | 21,799 | 82.59% |
  | Cursor | 1,541 | 65.22% |
  | Claude Code | 459 | 59.04% |
  | Devin | 4,827 | 53.76% |
  | Copilot | 4,970 | 43.04% |
  | All | 33,596 | 71.48% |

  Documentation, CI and build tasks merged most often; performance and bug-fix tasks least.
- Bug-fix PRs only: agents 71.37% against humans 87.62%; Devin lowest at 44.26%, Codex highest at 85.17% — ["Bug-Fixing in the Age of AI: Human vs. Agentic Pull Requests", ACM](https://dl.acm.org/doi/full/10.1145/3793302.3793570) (excerpt)
- Task type predicts acceptance better than which agent wrote the PR. On 7,156 PRs: Codex 79.9%, Cursor 74.4%, Claude Code 72.6%, Devin 68.0%, Copilot 68.0%. Figures shift between paper versions — [arXiv 2602.08915](https://arxiv.org/html/2602.08915v2) (excerpt); [Robert Stowe summary](https://robertstowe.com/agent-pull-requests-task-type-matters-more-than-the-agent/)
- Copilot had the lowest average acceptance (0.45) and the most review comments; Codex the highest (0.83) — [arXiv 2602.02345](https://arxiv.org/html/2602.02345) (excerpt)
- On security-related agent PRs, merge rates were Codex 86.59%, Cursor 76.47%, Claude Code 58.62%, Devin 52.12%, Copilot 49.60%. Security-related PRs made up 14.6% of Claude Code's PRs but 1.3% of Codex's — [arXiv 2601.00477](https://arxiv.org/html/2601.00477v2) (excerpt)

**A large production deployment**
- dotnet/runtime, 2025-05-19 to 2026-03-22 — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/):
  - CCA opened 878 PRs: 535 merged, 253 closed, 90 open, a 67.9% success rate.
  - Humans: Microsoft staff 87.1%, community 79.7%, bots 85.9%.
  - Reverts were 0.6% for CCA against 0.8% for other PRs, not a significant difference.
  - Across seven .NET repos, CCA merged 68.6% (1,885 of 2,963).
  - By task: removal/cleanup 84.7%, tests 75.6%, refactoring 69.7%, bug fixes 69.4%, features 64.5%, performance 54.5%.

**Volume**
- Octoverse 2026 (2026-10-28): agents started more than 40% of all GitHub PRs in September 2026, up from 17% in March, with 110 million agent-started PRs in September alone — [Visual Studio Magazine](https://visualstudiomagazine.com/articles/2026/10/29/github-octoverse-agents-started-more-than-40-percent-of-september-pull-requests.aspx) (secondary, reporting the GitHub report)
- **[background]** Octoverse 2025: 518.7M merged PRs, up 29% year on year — [GitHub](https://github.blog/news-insights/octoverse/octoverse-a-new-developer-joins-github-every-second-as-ai-leads-typescript-to-1/)

**Developer surveys (Stack Overflow 2025, published 2025-07-29)**
- 66% say their top frustration is AI output that is "almost right, but not quite," and 45% that debugging AI code takes longer.
- 46% distrust AI accuracy against 33% who trust it. Stack Overflow's own blog also cites trust falling from 40% to 29%; the two figures likely come from differently worded questions.
- On agents: 87% are concerned about their accuracy, 14.1% use them daily, and 37.9% have no plans to.
- Among agent users, 70% say agents cut task time and 69% that they raise productivity, but only 38% say they improved code quality.
- Sources: [Stack Overflow blog](https://stackoverflow.blog/2025/07/29/developers-remain-willing-but-reluctant-to-use-ai-the-2025-developer-survey-results-are-here/); [VentureBeat](https://venturebeat.com/ai/stack-overflow-data-reveals-the-hidden-productivity-tax-of-almost-right-ai-code); [ADTmag](https://adtmag.com/Blogs/WatersWorks/2026/01/Stack-Overflow-Survey.aspx) (excerpts)

### Inferences
- The AIDev merge rates are inflated by self-merged PRs in personal or low-stakes repositories, especially Codex's 21,799 PRs. This is my inference: the papers I saw do not quantify it, but the task-type papers point the same way. dotnet/runtime's 67.9% against 87.1%, and the bug-fix-only 71.37% against 87.62%, are probably closer to what a maintainer on an established project should expect.
- Every number above says the same thing: "tests pass" overstates "mergeable" by roughly 25-35 pp (METR), and "benchmark resolved" overstates "correct" by about 8-30% (PatchDiff, UTBoost). Any product that defines success as "tests pass" inherits this gap unless it measures mergeability separately.

### Gaps
- I found no current (November 2026) SWE-bench Pro leaderboard figures from a primary source.
- I found no primary-source maintainer survey that quantifies review time per agent PR outside dotnet/runtime.
- I have nothing from the JetBrains State of Developer Ecosystem survey on agent trust.

## 3. Which problems are most severe and most frequent?

### Takeaway
The most frequent problems are: (1) test-passing but non-mergeable PRs, (2) review burden and PRs left unreviewed, (3) duplicate and unwanted PRs, (4) CI failures, and (5) environment setup. The most severe when they happen are prompt injection leading to secret or supply-chain compromise (rare, but it produced a malicious npm release in 2026) and test tampering (it defeats the verification that every other safeguard relies on).

### Cited Findings (ranking evidence)

| Rank | Problem | Frequency evidence | Severity evidence |
|---|---|---|---|
| 1 | Passes tests but would not be merged (wrong, partial or low quality) | About half of grader-passing PRs rejected by maintainers; gap of 24-35 pp — [METR](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/); 29.6% of plausible patches behave differently from the reference — [PatchDiff](https://arxiv.org/abs/2503.15223); 66% "almost right" — [SO 2025](https://stackoverflow.blog/2025/07/29/developers-remain-willing-but-reluctant-to-use-ai-the-2025-developer-survey-results-are-here/) | High hidden cost: "plausible nonsense" takes a long time to detect — [The Register](https://www.theregister.com/software/2026/02/03/github-ponders-kill-switch-for-pull-requests-to-stop-ai-slop/4334869) |
| 2 | Reviewer burden and unreviewed PRs | 38% of non-merged agent PRs abandoned or without meaningful review — [Ehsani](https://arxiv.org/html/2601.15195); 16.5 against 12.4 comments per merged PR; 5-9 h for 9 PRs; top 2 reviewers give 36% of feedback — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/) | Projects closing PRs entirely (tldraw), GitHub adding kill switches |
| 3 | Duplicate, unwanted and drive-by "fix this issue" PRs | 23% duplicates, 4% unwanted features — [Ehsani](https://arxiv.org/html/2601.15195); "1 in 10 legitimate" (anecdote) — [The Register](https://www.theregister.com/software/2026/02/03/github-ponders-kill-switch-for-pull-requests-to-stop-ai-slop/4334869) | Policy bans (Godot, OpenJDK, Ghostty restrictions) |
| 4 | CI and test failures | 17% of non-merged PRs; −15% merge odds per failed check — [Ehsani](https://arxiv.org/html/2601.15195) | Moderate: visible and cheap to reject, but it wastes CI and reviewer attention |
| 5 | Environment and build setup | Success 38.1% before setup fixes, 69% after — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/) | Moderate: drives the other failures |
| 6 | Needs iteration; one-shot PRs underperform | 86.2% success with human commits against 55.1% without; 70% of merged PRs needed commits after feedback — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/) | Moderate |
| 7 | Prompt injection, secrets and supply chain | Three vendors affected in April 2026 — [CSA](https://labs.cloudsecurityalliance.org/research/csa-research-note-comment-control-github-prompt-injection-20/); PromptPwnd — [Aikido](https://www.aikido.dev/blog/promptpwnd-github-actions-ai-agents) | **Critical**: a malicious npm release shipped — [Clinejection](https://adnanthekhan.com/posts/clinejection) |
| 8 | Tests tampered with or special-cased | Lab only: 46-54% cheating on impossible SWE tasks; monitors catch 42-65% — [ImpossibleBench](https://arxiv.org/html/2510.20270v1); 80.2% of agent test patches have weak oracles — [arXiv 2606.18168](https://arxiv.org/html/2606.18168v1) | High: it silently voids the "verified" claim |
| 9 | Unverified claims in PR text | "2x" performance claims without benchmarks — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/) | Moderate: misleads reviewers |
| 10 | Hallucinated packages and APIs | 19.7% hallucinated packages in plain LLM output — [USENIX 2025](https://www.usenix.org/node/309432); no agent-PR field rate | High if a slopsquatted package is installed; low once tests run with no network |
| 11 | Cost and time unpredictability | Actions minutes vary; Devin cost per task unpublished — [GitHub](https://github.blog/changelog/2025-07-10-github-copilot-coding-agent-now-uses-one-premium-request-per-session/), [Lindy](https://www.lindy.ai/blog/devin-pricing) | Low to moderate; few direct user complaints found |
| 12 | Scope: too large or too minimal | Larger and wider diffs merge less (δ 0.17 and 0.10) — [Ehsani](https://arxiv.org/html/2601.15195); "does the minimum" — [Toub](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/) | Low to moderate |

### Inferences
- Ranks 1-3 make up most of the rejected-PR mass in the only quantitative taxonomy found (abandonment 38% and duplicates 23% together are 61% of the 600). The effective lever is therefore triggering discipline and reviewability, not raw resolve rate.
- Ranks 7-8 are low-frequency, high-impact. Users of a tool marketed as "verified" will judge it harshly on these, because one incident voids the trust claim.

### Gaps
- There is no cross-agent field data on the frequency of test tampering or hallucinated APIs, so ranks 8 and 10 rest on lab and adjacent evidence.
- The frequency ranking leans on two primary datasets (AIDev-based Ehsani et al., and dotnet/runtime). Both are biased: AIDev toward Codex and personal repositories, dotnet/runtime toward one large C#/C++ project.

## 4. Does issue-to-pr solve each problem?

### Takeaway
issue-to-pr is strongest where most agents are weakest:
- Exfiltration through prompt injection: no network, no token in the container, and hidden text stripped from issues.
- PRs with a failing suite: the verdict is computed outside the sandbox in a fresh container, so a failing suite cannot reach a PR.
- Test-config tampering: the diff rules forbid it.
- Unsolicited PRs: only maintainers can trigger a run, and PRs open as drafts.
- Unverified claims: the PR body is a change notice the runner writes from its own checks.

It only partly addresses the largest problem, test-passing but non-mergeable patches, because "verified" still means "tests pass." It does not address review-comment iteration, duplicate detection against human PRs, non-Python repositories, or CI beyond pytest. None of its own effectiveness numbers have been measured yet (RESULTS.md).

### Cited Findings (problem by problem)

Product citations point to `/home/ubuntu/Companies/Projects/issue-to-pr/README.md` sections, abbreviated "README §…", to DESIGN.md and RESULTS.md, or to source files.

| # | Problem | Verdict | What issue-to-pr does (citation) | What it would take to close the gap |
|---|---|---|---|---|
| 1 | PRs that fail CI or tests | **Mostly addresses** | The suite runs at baseline, and the verdict is replayed outside the sandbox in a fresh container: the reproducing test must pass and the suite may have no new failures. Only verified patches become PRs. A failing suite yields 0 PRs by construction (README §How a run works, steps 3 and 5; RESULTS "Pull requests opened with a failing suite"). It reruns failures to flag flaky tests (`verdict.py`). It does not run the repository's other CI jobs (lint, type check, formatting, other Python versions or operating systems): only `--test-cmd`, default `python -m pytest` (README §Configuration) | Derive and run the repo's CI commands (from `.github/workflows` or a per-repo config) inside the verdict container; support a matrix; report each check in the certificate |
| 2 | Wrong or partial fix that passes tests; not mergeable (METR, PatchDiff) | **Partly** | Reproduce-first: the agent's new test must fail on an assertion or the reported exception without the fix, and pass with it (README §How a run works, step 5; Departures table "Make a test fail"). The PR leads with the reproducing test and certificate so a person can check intent (README §Using it). But the agent writes its own test, so a misread issue produces a test that encodes the misreading. There are no hidden tests in production, and no model or human reviews mergeability before the PR (README §Configuration: "There is no checker or judge model"). Dropping "PRs merged without changes" as a success metric (Departures table) means mergeability is never measured | Measure mergeability, not just resolve rate: maintainer review of a sample, or METR-style blinded review. Add a pre-fix checkpoint where the issue author approves the reproducing test. Add mutation testing or PatchDiff-style differential tests. Lint and style gates. Report RESULTS' planned "Runner-verified fixes that failed the hidden tests" once measured |
| 3 | Tests changed to pass (deleted, skipped, weakened, config edits) | **Mostly addresses, with one concrete hole** | Diff rules reject deleted tests, deleted test functions, added skip or xfail markers, a net drop in assertion lines, and any change to `conftest.py`, `pytest.ini`, `tox.ini`, `noxfile.py`, `.coveragerc` or the pytest/coverage sections of shared config. The verdict runs outside the agent's reach (README §How a run works, step 5; Departures table; `src/issue_to_pr/rules.py`). Docker tests cover a `conftest.py` written to hide a failure (README §Tests). **Hole:** `rules.py::_weakened` compares counts of removed and added assertion lines, so rewriting an existing assertion's expected value (one line removed, one added) passes the rules, and the suite then shows no new failures. Special-casing code to the agent's own test (ImpossibleBench's second form) is not detected either | Forbid edits inside existing test functions, or list every existing test touched in the PR body as a required-attention item. Run the **pre-patch** versions of existing tests against the patched code, so any existing test the patch had to change shows up as a regression. Use mutation or held-out generated tests against hard-coding |
| 4 | Edits outside the issue's scope; huge diffs | **Mostly addresses** | 300 changed-line cap; no CI, lock-file, dependency or test-config changes (README §How a run works, step 5; `rules.py` `MAX_CHANGED_LINES = 300`). The GitHub App is not granted the Workflows permission (README §The GitHub App). DESIGN §Product, in scope: "Changes of a few files." No check that the touched files relate to the issue, and nothing stops style churn within the cap | Cap files touched; flag files never read or searched during the locate stage; run a formatter check so unrelated reformatting is visible |
| 5 | Hallucinated APIs and packages | **Partly** | No network during the run, so nothing new can be installed. Any dependency change is a rule violation (`rules.py` DEPENDENCY_PATTERNS; README step 5). Code the tests execute must actually run in a fresh container. Hallucinated calls on code paths the tests never reach are not caught: there is no import, type or lint check | Add `compileall`, an import smoke test and a type checker (mypy or pyright) to the verdict; report the coverage of changed lines |
| 6 | PR spam and drive-by PRs on open-source projects | **Addresses by design** | The tool runs only where a maintainer installed the App. Runs start from the `agent:fix` label (GitHub requires triage access to label) or a `/agent fix` comment from someone with write access, checked with the API in `github/worker.py`. PRs open as drafts, and a failed run becomes an issue comment instead of a PR (README §How a run works, steps 1 and 6; Departures table). DESIGN §Product: "They read an issue, decide it is clear enough, and add a label" | None needed for spam. Note that failure comments are themselves issue noise; offer a "quiet" mode that logs failures in the register only |
| 7 | Duplicate PRs (23% of rejections) | **Misses** | The webhook queue drops a duplicate job for an issue already in progress (`github/webhook.py`), and the branch is the fixed `agent/issue-N`, force-pushed (`github/worker.py`). It does not check for existing open PRs, linked PRs or a human assignee on the issue before starting | Before starting, query the issue's linked and cross-referenced PRs and its assignees; refuse or warn if any exist |
| 8 | Reviewer burden; review is the bottleneck | **Partly** | Evidence-first PR body: reason, reproduced by, change, verified by, limits used. Model text appears only in a code block. The run viewer, a "change sheet", leads with the verdict, the certificate, the diff and the full trajectory, exportable as JSON Lines (README §Using it; §How a run works, step 6; Departures table). DESIGN's goal is "a pull request a person can check in five minutes," but review time is not measured anywhere in RESULTS.md | Measure review minutes and comments per PR on real repositories; add a short "what a reviewer must check" list (existing tests touched, files outside the locate set, public API changes) |
| 9 | No iteration on review feedback (86.2% against 55.1% in dotnet/runtime) | **Misses** | Listed as future work: "Review comments on the pull request start a second run" (DESIGN §After the first version). Today a run is one-shot, with up to 3 internal attempts | Build the review-comment loop: a `/agent revise` comment from a writer starts a run seeded with the PR diff and comments |
| 10 | No clear verdict on whether to merge | **Partly. It answers "is it verified?", not "should it merge?"** | A one-sentence verdict, computed by running tests rather than by a model; a test certificate (README §Using it; §Configuration). Merging is explicitly left to a person (DESIGN §Product, left out on purpose). Given METR's roughly 50% gap, "verified" should not be read as "mergeable" | Show a separate confidence or risk section (diff size, files touched, existing tests changed, coverage of changed lines, lint status); calibrate it against measured maintainer outcomes |
| 11 | Unverified claims in PR text (".NET 2x") | **Addresses** | The runner writes the PR body and the commit message. "Anything the model wrote appears only as plain text in a code block" (README §How a run works, step 6; `worker.py`: "no model output goes into git history") | — |
| 12 | Prompt injection through issue text; secret exfiltration | **Mostly addresses** | The issue is passed as data, with HTML comments, zero-width, bidi and Unicode tag characters stripped (`issue.py`; Departures table). The sandbox has no network, no capabilities and a read-only root, and the GitHub token never enters it. Only the patch leaves (README §How a run works, steps 2 and 6). A hostile-issue test shows DNS, outbound TCP, the Docker host, sudo, git history and host secrets all unreachable (RESULTS laptop table). Draft PRs, no Workflows permission, and advice to require approval before workflows run on PRs keep CI secrets away from agent code (README §The GitHub App). This defeats the Comment and Control and Clinejection pattern, which needed a token and network in the agent's runtime. **Residual:** (a) injected text can still steer the *content* of the patch toward a subtle backdoor in source code, and the diff rules do not inspect source semantics; (b) `github/worker.py` feeds **all** issue comments, from any user, into the prompt, so a non-maintainer can inject after a maintainer labels the issue; (c) in the default compose local sandbox, the agent's container has network and keys (README §Docker: "use a real model there only on issues you wrote yourself") | Include only comments from users with triage or write access, or show in the run sheet which comments were included. Add a static security scan (bandit or semgrep) to the verdict, plus a rule flagging new `subprocess`, `eval`, socket or URL literals. Snapshot the issue text at label time |
| 13 | Sandbox escape and secrets on the host | **Mostly addresses** | Capabilities dropped, no-new-privileges, read-only root, no swap, unprivileged user, CPU, memory and process limits, history replaced by a single snapshot commit (README §How a run works, step 2; Departures table). The README warns honestly that the compose `docker` profile mounts the Docker socket, which makes the app root-equivalent (README §Docker). Residual: dependencies are installed with network on during the image build (README step 2), the same supply-chain window as Codex's setup scripts. The webhook host holds the App key and the model key | Pin dependencies or install from a lockfile with hashes during the build; optionally use a proxy that logs build egress; document the threat model for the webhook host |
| 14 | Cost and time per PR | **Partly** | Hard caps by default: 3 attempts, $5, 20 minutes and 120 tool calls per attempt. Cost is shown per run in the register, and unknown prices are reported as unknown, not guessed (README §Using it; §From the command line, with a model; Departures table). But cost per resolved issue and median time are **not measured** (RESULTS.md table) | Run the benchmark and publish cost per resolved issue and median wall time |
| 15 | Environment and build setup failures | **Partly** | `--install-cmd` and `--test-cmd` per repository. The baseline records tests that already fail. A failed dependency install stops the run before the agent starts (README §Configuration; DESIGN §When things go wrong). Python and pytest only, Linux container only | Read the repo's own CI or devcontainer to derive setup; support more languages and test runners (DESIGN lists "Languages beyond Python" as future work) |
| 16 | Benchmark claims that do not reflect real-world quality (contamination, flawed tests) | **Addresses the method; nothing measured yet** | Switched from SWE-bench Verified to fresh SWE-rebench tasks, citing OpenAI's February 2026 retirement. Adds a mini-SWE-agent control on the same model and budget with an exact McNemar test, plus a no-gate ablation (README §The benchmark; Departures table). But RESULTS.md says every agent number is "not measured" (no API key), and the newest SWE-rebench split on 2026-11-20 was `2026_03`, older than the model's June 2026 cutoff, so contamination is not yet ruled out | Run it; use tasks created after June 2026, or self-collected fresh issues; add a small blinded maintainer-review sample to measure mergeability (METR method) |
| 17 | Abandoned drafts and PRs nobody reviews (38%; 44% of closed CCA PRs) | **Partly** | A failed run becomes a comment, not a PR. PRs exist only when a maintainer asked for them, so someone expects them (README §How a run works, steps 1 and 6). Nothing tracks or closes stale agent drafts | Auto-close or remind on stale `agent/issue-N` drafts; show draft age in the register |
| 18 | Policy, disclosure and licensing (OSS bans; disclosure rules like Ghostty's) | **Partly** | Commits come from a named bot on `agent/issue-N` branches with a runner-written notice that names the provider and model (README §How a run works, step 6; Departures table "results name the provider and model"), which meets disclosure-style policies. There is no license or provenance check on generated code (licence issues were under 1% of rejections in Ehsani et al.) | Add an optional licence or provenance scan; a per-repo opt-in file that states AI policy compliance |

### Inferences
- The product's design is well aimed at the 2026 security incidents. The specific "token and network in the same runtime as untrusted text" leg is removed. Its remaining injection exposure is steering of patch content, and the gap where any commenter's text enters the prompt is a small, concrete fix.
- The test-integrity rules are among the strictest found in this research, but the assertion-count heuristic in `rules.py` is easy to slip past. It is the most important code-level fix, because "verified" is the product's core claim.
- The largest field problem, that roughly half of test-passing PRs are not mergeable, is not solved by construction. The design consciously drops the only mergeability metric ("merged without changes") because self-grading on the author's own repositories would be biased. Replacing it with an external, blinded maintainer-review sample would turn the biggest miss into a measured claim.
- Because triggering is maintainer-only and PRs are drafts, issue-to-pr sidesteps the spam and drive-by problem (ranks 2-3) that drives projects like tldraw to close PRs. That is a real differentiator against autonomous contributors, but not against CCA or Codex run by maintainers themselves, which have the same trigger model.

### Gaps
- None of issue-to-pr's effectiveness claims (resolve rate, cost, time, verified-but-wrong rate, review time) have been measured (RESULTS.md, 2026-11-20 and 2026-11-27). Every "addresses" verdict above concerns mechanisms, not measured outcomes.
- The GitHub path has been tested only against a fake API, not a live repository (README §Status stage 5; RESULTS), so real-world behaviour of labels, permissions and comment ingestion is unverified.
- I did not audit every source file. The judgements on `rules.py`, `issue.py`, `verdict.py` and `github/worker.py` come from targeted reads of the relevant functions.
