issue-to-pr opened a draft pull request with a verified fix: https://github.com/geetam-test/durations/pull/99

It needs a careful review before merging. The patch changes 1 existing test.

Cost on your Anthropic key: $0.0021 for 28,256 input tokens, 19,676 of them read from the cache and 1,679 output tokens · Claude Haiku 5.5 (`claude-haiku-5-5`), effort `high` · cap $0.05

Workflow run: https://github.example.test/geetam-test/durations/actions/runs/4242

The `issue-to-pr` label has been removed.

---

> [!NOTE]
> Opened by issue-to-pr, a GitHub Action in this repository's own workflow, as a draft. A person reviews and merges.

> [!WARNING]
> **Needs review: this change edits existing tests.** A fix sometimes has to, but a rewritten expectation is also how a wrong fix gets a green suite. Check each one below before merging.
> - `tests/test_durations.py::test_format`: edited

**Runner's verdict: verified, needs review.** The fix passes the runner's check, but it changes existing tests; read them below before merging.

Fixes #7.

**Reason for change:** format_duration drops the seconds when there are also minutes or hours

**Reproduced by:** `tests/test_durations.py::test_format[90-1m30s]` failed before the change with `AssertionError`:

```text
AssertionError: assert '1m' == '1m30s'
  
  - 1m30s
  + 1m
```

**Change**

| File | Added | Removed |
|---|---:|---:|
| `durations/__init__.py` | 1 | 1 |
| `tests/test_durations.py` | 4 | 1 |

**Existing tests changed**

The patch changes 1 existing test.

`tests/test_durations.py::test_format`

```diff
-@pytest.mark.parametrize("seconds, text", [(0, "0s"), (45, "45s"), (3600, "1h"), (5400, "1h30m")])
+@pytest.mark.parametrize(
+    "seconds, text",
+    [(0, "0s"), (45, "45s"), (90, "1m30s"), (3600, "1h"), (3605, "1h5s"), (3725, "1h2m5s"), (5400, "1h30m")],
+)
```

**Verified by:** a fresh container built from base commit `8c21c5e6e1ee`. The reproducing test passes after the change; whole suite 18 passed, no new failures; every changed source file compiles and imports, with no unknown name or module attribute on an added line.

**Limits used:** attempt 1 of 3 · 8 tool calls · $0.0021 · model `anthropic:claude-haiku-5-5`

**Tests run:** `python -m pytest` (found in the repository): the reproducing test `tests/test_durations.py::test_format[90-1m30s]`, then the whole suite, in a fresh container with no network

**Cost on your Anthropic key:** $0.0021 for 28,256 input tokens, 19,676 of them read from the cache and 1,679 output tokens · Claude Haiku 5.5 (`claude-haiku-5-5`), effort `high` · cap $0.05

**Workflow run:** https://github.example.test/geetam-test/durations/actions/runs/4242

**The agent's plan**, written by the model and shown as plain text:

```text
Root cause: in durations/__init__.py, format_duration only appended the seconds component when there were no hours or minutes (`if not parts:`). Any non-zero seconds next to an hours or minutes component were silently dropped, so 90 -> "1m" and 3725 -> "1h2m".

Fix: change the condition to `if secs or not parts:`. Seconds are now emitted whenever they are non-zero, and the "0s" fallback for zero is kept. Whole minutes and hours are unchanged (3600 -> "1h", 5400 -> "1h30m"), and values under a minute are unchanged.

Test: in tests/test_durations.py I added cases to the existing test_format parametrization: (90, "1m30s"), (3605, "1h5s") and (3725, "1h2m5s"). Existing expectations were not changed. Before the fix, the three new cases failed with AssertionError ('1m' != '1m30s', '1h' != '1h5s', '1h2m' != '1h2m5s'). After the fix the full suite passes (18 passed).


<invoke name="submit">
<parameter name="summary">format_duration no longer drops the seconds when there are also hours or minutes: 90 now gives "1m30s" and 3725 gives "1h2m5s".
```

Run `20261130-164932-abd1c6`
