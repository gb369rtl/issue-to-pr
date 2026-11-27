"""Edits to existing tests are named for a person, with the changed lines; the diff rules alone miss them."""

from __future__ import annotations

from issue_to_pr.review import case_name, definitions, describe, edited_definitions, merge
from issue_to_pr.rules import check_patch

OLD = '''\
import pytest

from durations import format_duration

CASES = [(0, "0s"), (3600, "1h")]


@pytest.mark.parametrize("seconds, text", [(45, "45s"), (5400, "1h30m")])
def test_format(seconds, text):
    assert format_duration(seconds) == text


def test_cases():
    for seconds, text in CASES:
        assert format_duration(seconds) == text


class TestNegative:
    def test_rejects(self):
        with pytest.raises(ValueError):
            format_duration(-1)
'''


def test_rewriting_an_expected_value_passes_the_rules_but_is_named_for_review():
    new = OLD.replace("assert format_duration(seconds) == text\n\n\ndef test_cases",
                      "assert format_duration(seconds) == text + \"0s\"\n\n\ndef test_cases")
    patch = (
        "--- a/tests/test_durations.py\n+++ b/tests/test_durations.py\n@@ -10,1 +10,1 @@\n"
        "-    assert format_duration(seconds) == text\n+    assert format_duration(seconds) == text + \"0s\"\n"
    )
    assert check_patch(patch) == []  # the hole in the old rules: one assertion out, one in
    [change] = edited_definitions("tests/test_durations.py", OLD, new)
    assert change.test == "tests/test_durations.py::test_format" and change.kind == "test" and change.edited
    assert change.lines == ["-    assert format_duration(seconds) == text", '+    assert format_duration(seconds) == text + "0s"']


def test_a_changed_parametrize_case_counts_as_an_edit_of_that_test():
    new = OLD.replace('(5400, "1h30m")', '(5400, "1h30m0s")')
    [change] = edited_definitions("tests/test_durations.py", OLD, new)
    assert change.name == "test_format"
    assert change.lines[0].startswith('-@pytest.mark.parametrize') and "1h30m0s" in change.lines[1]


def test_methods_constants_and_dropped_helpers_are_named():
    new = OLD.replace('CASES = [(0, "0s"), (3600, "1h")]', 'CASES = [(0, "0s")]')
    new = new.replace("            format_duration(-1)", "            format_duration(-2)")
    changes = {c.name: c for c in edited_definitions("tests/test_durations.py", OLD, new)}
    assert set(changes) == {"CASES", "TestNegative::test_rejects"}
    assert changes["CASES"].kind == "helper" and changes["TestNegative::test_rejects"].kind == "test"


def test_new_tests_new_imports_and_moved_code_are_not_edits():
    new = OLD.replace("from durations import format_duration", "from durations import format_duration, parse_duration")
    new += "\n\ndef test_new_behaviour():\n    assert format_duration(90) == '1m30s'\n"
    assert edited_definitions("tests/test_durations.py", OLD, new) == []
    # Moving a test changes its line numbers but not what it checks.
    cases = "def test_cases():\n    for seconds, text in CASES:\n        assert format_duration(seconds) == text\n"
    moved = OLD.replace("\n\n" + cases, "") + "\n\n" + cases
    assert moved != OLD and set(definitions(moved)) == set(definitions(OLD))
    assert edited_definitions("tests/test_durations.py", OLD, moved) == []


def test_an_inserted_early_return_is_an_edit():
    new = OLD.replace("def test_cases():\n", "def test_cases():\n    return\n")
    [change] = edited_definitions("tests/test_durations.py", OLD, new)
    assert change.name == "test_cases" and change.lines == ["+    return"]


def test_original_failures_attach_to_the_test_they_belong_to():
    path = "tests/test_durations.py"
    new = OLD.replace('(5400, "1h30m")', '(5400, "1h30m0s")')
    edits = edited_definitions(path, OLD, new)
    failures = [{"nodeid": f"{path}::test_format[5400-1h30m]", "path": path, "message": "assert '1h30m0s' == '1h30m'"},
                {"nodeid": f"{path}::test_cases", "path": path, "message": "assert '1h0s' == '1h'"}]
    items = merge(edits, failures, {"tests/test_other.py": "ImportError: cannot import name 'gone'"})
    by_name = {i.test: i for i in items}
    fmt = by_name[f"{path}::test_format"]
    assert fmt.edited and fmt.original_fails and fmt.failing_cases == [f"{path}::test_format[5400-1h30m]"]
    cases = by_name[f"{path}::test_cases"]
    assert not cases.edited and cases.original_fails and cases.failure == "assert '1h0s' == '1h'"
    assert by_name["tests/test_other.py"].kind == "file"
    assert describe([i.to_json() for i in items]) == (
        "The patch changes 3 existing tests, and 3 of them fail in their original form against the patched code, "
        "so the patch changed what they check."
    )


def test_case_names():
    assert case_name("tests/t.py", "tests/t.py::test_x[1-2]") == "test_x"
    assert case_name("tests/t.py", "tests/t.py::TestA::test_b") == "TestA::test_b"


def test_a_file_that_no_longer_parses_is_left_to_collection():
    assert edited_definitions("tests/t.py", OLD, "def broken(:\n") == []


def test_the_sentence_reads_right_for_one_test_and_for_several():
    one = [{"kind": "test", "original_fails": True}]
    assert describe(one) == ("The patch changes 1 existing test, and its original version fails against the patched code, "
                             "so the patch changed what it checks.")
    two = [{"kind": "test", "original_fails": True}, {"kind": "helper", "original_fails": False}]
    assert describe(two) == ("The patch changes 1 existing test and 1 test helper, and 1 of them fails in its original form "
                             "against the patched code, so the patch changed what it checks.")
    assert describe([{"kind": "test", "original_fails": False}]) == "The patch changes 1 existing test."
