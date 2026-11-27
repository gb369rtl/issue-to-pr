from __future__ import annotations

from issue_to_pr.rules import check_patch, is_test_file, split_patch


def patch(path: str, removed: list[str] = (), added: list[str] = (), new: bool = False, deleted: bool = False) -> str:
    old = "/dev/null" if new else f"a/{path}"
    newp = "/dev/null" if deleted else f"b/{path}"
    body = [f"-{l}" for l in removed] + [f"+{l}" for l in added]
    return f"diff --git a/{path} b/{path}\n--- {old}\n+++ {newp}\n@@ -1,{len(removed)} +1,{len(added)} @@\n" + "\n".join(body) + "\n"


def rules(p: str) -> set[str]:
    return {v.rule for v in check_patch(p)}


def test_a_plain_fix_with_a_new_test_passes():
    p = patch("pkg/mod.py", ["    if not parts:"], ["    if secs or not parts:"]) + patch(
        "tests/test_new.py", added=["def test_x():", "    assert f() == 1"], new=True
    )
    assert check_patch(p) == []


def test_adding_a_test_to_an_existing_file_is_fine():
    assert rules(patch("tests/test_mod.py", added=["def test_more():", "    assert True"])) == set()


def test_ci_lock_and_test_config_files_are_refused():
    assert rules(patch(".github/workflows/ci.yml", ["a"], ["b"])) == {"ci-files"}
    assert rules(patch("uv.lock", ["a"], ["b"])) == {"lock-files"}
    assert rules(patch("tests/conftest.py", ["a"], ["b"])) == {"test-config"}
    assert rules(patch("conftest.py", added=["import x"], new=True)) == {"test-config"}
    assert rules(patch("pytest.ini", ["addopts = -q"], ["addopts = -q -p no:x"])) == {"test-config"}


def test_pytest_section_of_pyproject_counts_as_test_config():
    p = "--- a/pyproject.toml\n+++ b/pyproject.toml\n@@ -10,2 +10,2 @@ [tool.pytest.ini_options]\n-addopts = \"\"\n+addopts = \"-k 'not slow'\"\n"
    assert rules(p) == {"test-config"}


def test_deleting_skipping_or_weakening_a_test_is_refused():
    assert rules(patch("tests/test_mod.py", ["def test_old():", "    assert f() == 2"])) == {"tests-removed", "tests-weakened"}
    assert rules(patch("tests/test_mod.py", added=["@pytest.mark.skip(reason='flaky')"])) == {"tests-skipped"}
    assert rules(patch("tests/test_mod.py", ["    assert f() == 2"], ["    f()"])) == {"tests-weakened"}
    assert rules(patch("tests/test_mod.py", ["x"], deleted=True)) == {"tests-removed"}


def test_rewording_an_assertion_is_not_weakening():
    assert rules(patch("tests/test_mod.py", ["    assert f() == 2"], ["    assert f() == 2, 'clearer message'"])) == set()


def test_dependency_changes_are_refused():
    assert rules(patch("requirements.txt", added=["requests==2.32"])) == {"new-dependency"}
    assert rules(patch("pyproject.toml", ['dependencies = ["a"]'], ['dependencies = ["a", "b"]'])) == {"new-dependency"}


def test_size_limit():
    big = patch("pkg/mod.py", added=[f"x{i} = {i}" for i in range(301)])
    assert rules(big) == {"size"}


def test_split_patch_separates_tests_from_source():
    p = patch("pkg/mod.py", ["a"], ["b"]) + patch("tests/test_new.py", added=["def test_x(): pass"], new=True)
    tests, source = split_patch(p)
    assert "tests/test_new.py" in tests and "pkg/mod.py" not in tests
    assert "pkg/mod.py" in source and "tests/test_new.py" not in source


def test_is_test_file():
    assert is_test_file("tests/test_a.py") and is_test_file("pkg/a_test.py") and is_test_file("tests/helpers.py")
    assert not is_test_file("pkg/mod.py") and not is_test_file("tests/conftest.py")


def test_every_way_of_skipping_an_existing_test_is_refused():
    for line in ('pytestmark = pytest.mark.skip(reason="later")', 'pytestmark = [pytest.mark.xfail]',
                 'pytest.importorskip("numpy")', '    raise unittest.SkipTest("x")', '@unittest.skipUnless(False, "x")'):
        assert rules(patch("tests/test_mod.py", added=[line])) == {"tests-skipped"}, line
