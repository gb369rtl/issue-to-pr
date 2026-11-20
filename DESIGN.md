# Issue to PR

A coding agent that reads a GitHub issue, reproduces it with a failing test, fixes the code in a sandbox, and opens a pull request with its evidence. Every tool is reached over MCP.

**Stack:** Python, MCP, Docker, GitHub App, pytest, SWE-bench

> This is the design this project is built from. It is the same text the portfolio shows for this project.

---

# Overview

## What it is
A coding agent that takes a GitHub issue and returns a pull request. It reads the issue, reproduces the problem with a failing test, changes the code inside a locked-down container, runs the test suite, and opens a pull request that shows its plan and its test evidence. A person reviews and merges.

## The problem
Small, well-described bugs sit in a backlog for weeks. Each one needs an hour of someone's attention: find the code, reproduce it, fix it, run the tests, write it up. That hour is work an agent can do, as long as what comes out is a pull request a person can check in five minutes.

## How it works, in short
A label on an issue starts a run. The run gets a fresh container with the repository inside and no network. The agent has three sets of tools, all reached over MCP: read and edit the repository, run commands, run tests. It must first make a test fail for the reason the issue describes, then make it pass without breaking the others. It gets three attempts. A passing run becomes a pull request. A failing run becomes a comment that says what was tried.

## What it covers
- Starting from a label, a comment, or the command line
- Finding the code an issue is about
- Reproducing before fixing
- Edits as patches, checked before they are applied
- A sandbox with no network and no credentials
- Hard limits on attempts, tool calls, time and cost
- A pull request with the plan, the diff summary and the test output
- A resolve rate measured on SWE-bench Verified tasks and on my own issue set

## At a glance
| | |
|---|---|
| Input | One GitHub issue |
| Output | A pull request, or a comment explaining why not |
| Stack | Python, MCP, Docker, a GitHub App, pytest |
| Judged by | Issues resolved, cost per resolved issue, and zero pull requests with a failing suite |

## Where it stands
Designed end to end. It is the first of the three I am building, in the order on the Build tab.

---

# Architecture

## The parts

- GitHub issue
- Coding agent
- Repo and shell tools, MCP
- Docker sandbox (storage)
- Test run
- Pull request
- Reviewer (a person)

## How they connect

- GitHub issue -> Coding agent
- Coding agent -> Repo and shell tools, MCP  (edit, run)
- Repo and shell tools, MCP -> Docker sandbox
- Repo and shell tools, MCP -> Test run
- Test run -> Coding agent  (fail, retry)
- Test run -> Pull request  (pass)
- Pull request -> Reviewer

The loop in the middle is edit, test, retry. Only a passing run reaches the pull request, and only a person merges.

## What each part does
- **GitHub App.** Receives the webhook when an issue is labelled, and later opens the pull request. It holds the only credential in the system.
- **Runner.** A Python service that owns one run. It starts the container, drives the agent loop, counts attempts, enforces the limits and records every step.
- **Agent.** The model and a short system prompt. It can do nothing except call the tools it is given.
- **Tool servers.** Three small MCP servers that run inside the container: repository, shell and tests. They are the agent's whole world.
- **Sandbox.** One Docker container per run. The repository is cloned and its dependencies installed while the network is on. Then the network is cut for the rest of the run.
- **Run store.** A table of runs and steps, so any run can be read back later.

## What crosses each arrow
- **Issue to agent.** The title, the body and the comments, passed as data.
- **Agent to tools.** Tool calls with typed arguments.
- **Tools to tests.** A test selection goes in. A structured result comes out: which tests failed, and the last lines of each failure.
- **Tests to pull request.** Only a diff. The runner takes the patch out of the container and pushes it itself, so the container never holds a token.

---

# Technical

## A run, step by step
1. **Trigger.** Someone adds the label agent:fix to an issue. GitHub calls the app's webhook. The runner checks the signature, creates a run record and answers at once. The work happens in the background.
2. **Prepare the sandbox.** The runner builds or reuses an image for the repository, clones it at the current commit of the default branch, and installs the dependencies. Then it restarts the container with the network off, as a non-root user, with limits on CPU, memory, processes and time.
3. **Baseline.** It runs the test suite once before the agent touches anything and records which tests already fail. Those are not the agent's fault and are left out of the verdict.
4. **Locate.** The agent reads the issue, searches the code, opens the files it needs, and writes a short plan: what is wrong, which files change, and which test will prove it.
5. **Reproduce.** It writes or picks a test that fails for the reason in the issue, and runs it. If it cannot make a test fail, it stops and says so. A fix nobody can demonstrate does not become a pull request.
6. **Fix.** It edits through patches. Each patch is checked to apply cleanly before it is applied.
7. **Verify.** It runs the reproducing test, then the whole suite. The result comes back as structured data, not a wall of text.
8. **Retry.** If something fails, the failure goes back to the agent. It has three attempts in total.
9. **Review the diff.** Before anything leaves the sandbox, the runner checks the diff against fixed rules.
10. **Open the pull request.** The runner pushes a branch named agent/issue-N and opens a pull request with the plan, the files changed, the test that failed before and passes now, the attempts used, and the cost.
11. **Or stop.** When the attempts or a limit run out, it comments on the issue with what it tried and where it got stuck, and removes the label.

## The tools
| Server | Tool | What it does |
|---|---|---|
| repo | search_code | Text search across the repository |
| repo | read_file | A file, or a range of lines |
| repo | list_dir | Names in a directory |
| repo | apply_patch | Applies a unified diff after a dry run |
| repo | diff | The change so far |
| shell | run | One command, with a time limit and trimmed output |
| tests | list_tests | The tests the project has |
| tests | run_tests | Runs a selection and returns what passed, what failed, and the tail of each failure |

Every tool declares whether it only reads. The servers speak MCP over standard input and output inside the container, so the same three servers work with any MCP client.

## Rules the diff must pass
- No change to CI files, lock files or anything under .github
- No existing test deleted, skipped or weakened. New tests are welcome.
- A size limit, 300 changed lines to begin with
- No new dependency unless it is called out at the top of the pull request

A diff that breaks a rule is not pushed. The run ends as a comment.

## What it keeps
| Table | Fields |
|---|---|
| runs | repository, issue, base commit, status, attempts, tool calls, tokens, cost, duration, pull request link |
| steps | run, order, tool, arguments, result summary, milliseconds |

## Decisions, and what I turned down
- **MCP for every tool.** I could call Python functions directly. Going through MCP makes the tools reusable from any client and puts one clear boundary between the agent and the sandbox.
- **Reproduce first.** Without a failing test, passing tests prove nothing. This one rule removes most confident, wrong fixes.
- **Tests as the judge, a person as the merger.** The agent never merges and cannot push to the default branch.
- **The token stays outside.** Many designs give the sandbox a token so the agent can push. Here the runner pushes, so nothing inside the sandbox is worth stealing.
- **No network during the run.** The agent cannot look things up, which costs some convenience. In return, text in an issue cannot make the agent send anything anywhere.
- **Three attempts.** More attempts raise the resolve rate a little and the cost a lot. An agent still failing after three is usually on the wrong track.

## When things go wrong
| What happens | What the run does |
|---|---|
| Dependencies fail to install | Stops before the agent starts and comments with the error |
| The suite is already red | Records the failing tests and ignores them in the verdict |
| A test passes only on a re-run | Marks it flaky and does not count it as fixed |
| The agent repeats one action | The tool-call limit ends the run |
| The issue asks for something unsafe | The diff rules stop it, and the comment names the rule |
| The time or cost limit is reached | Ends the run and reports the last state |

## Limits per run
Three attempts, 40 tool calls, 20 minutes, and a cost ceiling set per repository.

---

# Build

## Build order
| Stage | What I build | It is done when |
|---|---|---|
| 1 | The three MCP servers, with their own tests | A script can search, patch and run tests in a sample repository through MCP alone |
| 2 | The loop for one issue, from the command line | It fixes a seeded bug in a demo repository and prints a diff |
| 3 | The sandbox: image build, network cut, limits | The same run works with the network off, and a hostile issue cannot reach anything |
| 4 | The baseline, the reproduce-first rule and the diff rules | A run with no failing test ends without a pull request |
| 5 | The GitHub App: webhook in, branch and pull request out | Labelling an issue in a test repository produces a pull request |
| 6 | Scoring | The table below is filled in and published |

## How it is measured
Two sets of issues.

**SWE-bench Verified.** A sample of 50 of its 500 tasks. Each task is a real issue from an open-source Python project, with the commit before the fix. A task counts as resolved only if the tests the real fix made pass now pass, and the tests that passed before still pass. The agent never sees those tests. Grading uses the benchmark's own Docker harness.

**My own set.** 20 issues written against repositories I control, with seeded bugs of known difficulty. This set tests the whole path, including the GitHub side.

| Number | Why it matters |
|---|---|
| Resolve rate | The headline |
| Cost per resolved issue | Whether it is worth running |
| Median time per run | Whether it is pleasant to use |
| Attempts used | Whether the limit is in the right place |
| Why the failures failed | Could not locate, wrong fix, broke other tests, or out of budget |

One rule is a requirement, not a score: no pull request is ever opened with a failing suite.

## After the first version
- Review comments on the pull request start a second run
- A cheaper model for locating, a stronger one for fixing
- Languages beyond Python

## Reading behind this design
- [SWE-bench Verified](https://openai.com/index/introducing-swe-bench-verified/): the benchmark and how it grades
- [Model Context Protocol](https://modelcontextprotocol.io): the tool protocol

---

# Product

## The problem
A maintainer has forty open issues. Ten are small: a wrong default, an off-by-one, a crash on empty input. Each is an hour of locating, reproducing, fixing and writing up, and none is urgent, so they wait.

## Who it is for
Maintainers and small teams who would rather review a pull request than write one.

## How someone uses it
They read an issue, decide it is clear enough, and add a label. They go back to their own work. Some minutes later there is a pull request. At the top it says what was wrong, which test failed before, and that the suite now passes. They read the diff, then ask for a change or merge it. If the agent could not do it, there is a comment that says what it tried, which often makes the issue easier for a person to pick up.

## In scope
- Issues with a clear expected behavior
- Repositories with a test suite
- Changes of a few files

## Left out on purpose
- Merging. A person does that.
- Design decisions and new features
- Repositories with no tests, because there is nothing to judge a fix against

## How success is judged
- Resolve rate on the two issue sets
- The share of its pull requests merged without changes
- Cost per resolved issue
- Zero pull requests with a failing suite

## Risks
| Risk | What stands in the way |
|---|---|
| A fix that passes the tests but is wrong | Reproduce-first, the plan at the top of the pull request, and human review |
| Text in an issue that tries to steer the agent | No network, no token in the sandbox, and the diff rules |
| Runaway cost | Limits on attempts, calls, time and money |
| Weakening tests to get to green | The diff rules reject it |

## What already exists
GitHub's own coding agent, Devin, OpenHands and SWE-agent all work in this space. This build is small on purpose. Its point is that every part is mine and measured: the tools, the sandbox, the rules and the score.
