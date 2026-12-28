"""The proof engine: does it name the right commit, and does it admit when it cannot?"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from reposleuth.edits import Edit, EditError, prepare, write
from reposleuth.evals.scenarios import SCENARIOS
from reposleuth.gitrepo import GitRepo, RepoError
from reposleuth.proof import Prover, TestSpec, split_command

CHECK = "import os, sys\nsys.path.insert(0, os.getcwd())\nfrom calc import f\nassert f() == 1\n"


@pytest.fixture
def check(tmp_path: Path) -> TestSpec:
    """A test for 'calc.f() returns 1' that lives outside the repository."""
    file = tmp_path / "check_calc.py"
    file.write_text(CHECK)
    return TestSpec("python check_calc.py", (file,))


def history(sandbox, length: int, added: int, broken: int) -> str:
    """Commits 1..length. The code appears at one commit and breaks at another. Returns the bad one."""
    culprit = ""
    for n in range(1, length + 1):
        files = {"n.txt": str(n)}
        if n == added:
            files["calc.py"] = "def f(): return 1\n"
        if n == broken:
            files["calc.py"] = "def f(): return 2\n"
        sha = sandbox.commit(f"Commit {n}", files)
        culprit = sha if n == broken else culprit
    return culprit


# ---------------------------------------------------------------------- the demo bugs are fair


@pytest.mark.parametrize("name", [s.id for s in SCENARIOS if s.bug])
def test_every_demo_shows_exactly_its_own_bug(demo, name: str) -> None:
    """The first benchmark had three bugs at once, so its 'right' answers were partly wrong."""
    built = demo(name)
    with Prover(GitRepo(built.repo), TestSpec(built.test_command, (built.test_file,))) as prover:
        assert prover.reproduce().outcome == "fails"
        assert prover.prove(built.culprit).status == "proven"
        assert prover.find_first_bad().commit == built.culprit


# ---------------------------------------------------------------------- proving one commit


def test_wrong_suspects_are_rejected_with_a_direction(sandbox, check: TestSpec) -> None:
    history(sandbox, 9, added=2, broken=5)
    with Prover(sandbox.open(), check) as prover:
        assert prover.prove("HEAD~4").status == "proven"
        assert prover.prove("HEAD~2").status == "already_failing"
        assert prover.prove("HEAD~6").status == "still_passing"
        assert prover.prove("HEAD~8").status == "no_parent"


def test_code_that_did_not_exist_yet_is_not_the_bug(sandbox, check: TestSpec) -> None:
    history(sandbox, 6, added=3, broken=6)
    with Prover(sandbox.open(), check) as prover:
        assert prover.run_at(sandbox.git("rev-parse", "HEAD~5")).outcome == "other_failure"
        proof = prover.prove("HEAD~3")  # the commit that added the code
        assert proof.status == "cannot_run"
        assert "another reason (ModuleNotFoundError)" in proof.summary


def test_another_problem_in_the_past_is_not_taken_for_the_bug(sandbox, check: TestSpec) -> None:
    """The test broke once before with a different error, and that was repaired."""
    sandbox.commit("Good", {"calc.py": "def f(): return 1\n"})
    other = sandbox.commit("Break it differently", {"calc.py": "def f(): return 1 + ''\n"})
    sandbox.commit("Repair it", {"calc.py": "def f(): return 1\n"})
    culprit = sandbox.commit("Break it", {"calc.py": "def f(): return 2\n"})
    for n in range(3):
        sandbox.commit(f"Harmless {n}", {"n.txt": str(n)})
    with Prover(sandbox.open(), check) as prover:
        proof = prover.prove(other)
        assert proof.status == "other_failure"
        assert "TypeError. Today it is AssertionError" in proof.summary
        assert prover.find_first_bad().commit == culprit


def test_a_test_that_fails_now_and_then_proves_nothing(sandbox, tmp_path: Path) -> None:
    """The test passes and fails in turns, which looks like a proof the first time."""
    counter = tmp_path / "counter"
    counter.write_text("0")
    file = tmp_path / "flaky.py"
    file.write_text(
        f"import pathlib, sys\np = pathlib.Path({str(counter)!r})\nn = int(p.read_text()) + 1\n"
        "p.write_text(str(n))\nsys.exit(1 if n in (2, 3) else 0)\n"
    )
    for n in range(3):
        sandbox.commit(f"Commit {n}", {"n.txt": str(n)})
    with Prover(sandbox.open(), TestSpec("python flaky.py", (file,))) as prover:
        assert prover.prove("HEAD~1").status == "flaky"


def test_old_compiled_files_are_not_reused(sandbox, check: TestSpec) -> None:
    """'return 1' and 'return 2' have the same size. Python would take the old .pyc for the new code."""
    history(sandbox, 4, added=1, broken=3)
    os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
    with Prover(sandbox.open(), check) as prover:
        for _ in range(3):
            assert prover.run_at(prover.repo.resolve("HEAD~2"), again=True).outcome == "passes"
            assert prover.run_at(prover.repo.resolve("HEAD~1"), again=True).outcome == "fails"


def test_the_copy_is_tested_not_the_installed_original(sandbox, tmp_path: Path, monkeypatch) -> None:
    """A project installed with 'pip install -e' is importable from everywhere, in its current version."""
    sandbox.commit("Good", {"src/pkg/__init__.py": "VALUE = 1\n"})
    sandbox.commit("Bad", {"src/pkg/__init__.py": "VALUE = 2\n"})
    monkeypatch.setenv("PYTHONPATH", str(sandbox.root / "src"))
    file = tmp_path / "check.py"
    file.write_text("import pkg\nassert pkg.VALUE == 1\n")
    with Prover(sandbox.open(), TestSpec("python check.py", (file,))) as prover:
        assert prover.prove("HEAD").status == "proven"


# ---------------------------------------------------------------------- searching the history


@pytest.mark.parametrize(
    ("length", "added", "broken"), [(60, 40, 50), (60, 55, 58), (60, 1, 2), (60, 30, 31), (3, 1, 3), (2, 1, 2)]
)
def test_the_search_finds_the_first_bad_commit(sandbox, check, length: int, added: int, broken: int) -> None:
    culprit = history(sandbox, length, added, broken)
    with Prover(sandbox.open(), check) as prover:
        found = prover.find_first_bad()
    assert found.commit == culprit
    assert len(found.runs) <= 20


def test_the_search_starts_from_a_known_good_commit(sandbox, check: TestSpec) -> None:
    culprit = history(sandbox, 40, added=2, broken=30)
    with Prover(sandbox.open(), check) as prover:
        assert prover.find_first_bad("HEAD~20").commit == culprit
        assert len(prover.find_first_bad("HEAD~20").runs) < 9
        assert "does not pass" in prover.find_first_bad("HEAD~3").summary


def test_the_search_follows_a_merged_branch(sandbox, check: TestSpec) -> None:
    sandbox.commit("Good", {"calc.py": "def f(): return 1\n"})
    sandbox.git("checkout", "--quiet", "-b", "side")
    sandbox.commit("Harmless", {"a.txt": "a"})
    culprit = sandbox.commit("Break it", {"calc.py": "def f(): return 2\n"})
    sandbox.commit("Harmless too", {"b.txt": "b"})
    sandbox.git("checkout", "--quiet", "main")
    sandbox.commit("On main", {"c.txt": "c"})
    sandbox.git("merge", "--quiet", "--no-ff", "-m", "Merge", "side")
    sandbox.commit("Later", {"d.txt": "d"})
    with Prover(sandbox.open(), check) as prover:
        assert prover.find_first_bad().commit == culprit


def test_a_bug_as_old_as_the_code_is_reported_as_such(sandbox, check: TestSpec) -> None:
    culprit = history(sandbox, 12, added=7, broken=7)
    with Prover(sandbox.open(), check) as prover:
        found = prover.find_first_bad()
    assert found.commit == ""
    assert f"back to {culprit[:12]}" in found.summary
    assert "--good" in found.summary


def test_very_old_versions_fail_for_other_reasons(sandbox, tmp_path: Path) -> None:
    """Django showed this: today's test cannot work with an old interface, which says nothing about the bug."""
    culprit = ""
    for n in range(1, 81):
        body = (
            "def f(): return 1\n"
            if n < 50
            else "def f(new=0): return 1\n"
            if n < 60
            else "def f(new=0): return 2\n"
        )
        sha = sandbox.commit(f"Commit {n}", {"n.txt": str(n), "calc.py": body})
        culprit = sha if n == 60 else culprit
    file = tmp_path / "check.py"
    file.write_text(CHECK.replace("f() == 1", "f(new=5) == 1"))
    with Prover(sandbox.open(), TestSpec("python check.py", (file,))) as prover:
        assert prover.run_at(prover.repo.resolve("HEAD~40")).errors == ["TypeError"]
        found = prover.find_first_bad()
    assert found.commit == culprit
    assert len(found.runs) <= 16


def test_the_kind_of_error_is_recognised() -> None:
    from reposleuth.proof import _ERROR

    def kinds(text: str) -> set[str]:
        return {a or b for a, b in _ERROR.findall(text)}

    assert kinds("Traceback...\ndjango.core.exceptions.FieldError: Cannot resolve\n") == {"FieldError"}
    assert kinds("    def t():\n>       assert 1 == 2\nE       assert 1 == 2\n\nt.py:3: AssertionError\n") == {
        "AssertionError"
    }
    assert kinds("E   KeyError: 'x'") == {"KeyError"}
    assert kinds("AssertionError [ERR_ASSERTION]: Expected values") == {"AssertionError"}
    assert kinds("java.lang.NullPointerException: null") == {"NullPointerException"}
    assert kinds("--- FAIL: TestSum (0.00s)\n    sum_test.go:9: got 3") == set()
    assert kinds("  raise ValueError('x')  # not an error line") == set()


def test_no_search_when_the_test_passes_today(sandbox, check: TestSpec) -> None:
    history(sandbox, 3, added=1, broken=99)
    with Prover(sandbox.open(), check) as prover:
        assert prover.find_first_bad().commit == ""


# ---------------------------------------------------------------------- your folder is safe


def test_nothing_changes_in_the_original(sandbox, check: TestSpec) -> None:
    history(sandbox, 5, added=1, broken=3)
    (sandbox.root / "calc.py").write_text("work in progress")
    (sandbox.root / "new.txt").write_text("not committed")
    before = sandbox.git("status", "--porcelain"), sandbox.git("worktree", "list"), sandbox.git("for-each-ref")
    with Prover(sandbox.open(), check) as prover:
        prover.find_first_bad()
        prover.try_fix([Edit(path="calc.py", find="return 2", replace="return 1")])
        copy = prover.copy
    assert not copy.exists()
    assert (sandbox.root / "calc.py").read_text() == "work in progress"
    after = sandbox.git("status", "--porcelain"), sandbox.git("worktree", "list"), sandbox.git("for-each-ref")
    assert before == after


def test_a_test_file_in_the_repository_is_used_as_it_is_now(sandbox) -> None:
    """Older commits do not have the new test, so the current one is put into every version."""
    history(sandbox, 5, added=1, broken=3)
    (sandbox.root / "tests").mkdir()
    (sandbox.root / "tests" / "test_new.py").write_text("import calc\ndef test_f(): assert calc.f() == 1\n")
    with Prover(sandbox.open(), TestSpec("pytest -q tests/test_new.py::test_f")) as prover:
        assert prover.test_files == ["tests/test_new.py"]
        assert prover.prove("HEAD~2").status == "proven"


def test_a_committed_test_is_used_for_older_versions_too(sandbox) -> None:
    """The new test was added to an existing file. Older versions of that file pass, but say nothing."""
    sandbox.commit("Good", {"calc.py": "def f(): return 1\n", "test_calc.py": "def test_old(): pass\n"})
    culprit = sandbox.commit("Break it", {"calc.py": "def f(): return 2\n"})
    sandbox.commit("Harmless", {"n.txt": "1"})
    sandbox.commit("Add a failing test", {"test_calc.py": "import calc\ndef test_f(): assert calc.f() == 1\n"})
    for command in ("pytest -q test_calc.py", "python -m pytest -q test_calc.py::test_f"):
        with Prover(sandbox.open(), TestSpec(command)) as prover:
            assert prover.find_first_bad().commit == culprit


def test_a_commit_that_only_adds_the_test_is_not_blamed(sandbox) -> None:
    """Here the command does not say which file holds the test, so older versions run without it."""
    sandbox.commit("Broken from the start", {"calc.py": "def f(): return 2\n", "tests/__init__.py": ""})
    sandbox.commit("Harmless", {"tests/test_a.py": OLD_TEST})
    sandbox.commit("Add a failing test", {"tests/test_b.py": OLD_TEST.replace("True", "calc.f() == 1")})
    with Prover(sandbox.open(), TestSpec("python -m unittest discover")) as prover:
        proof = prover.prove("HEAD")
        assert proof.status == "only_tests_changed"
        assert "--with-file" in proof.summary


OLD_TEST = "import unittest, calc\nclass T(unittest.TestCase):\n    def test_it(self): self.assertTrue(True)\n"


def test_a_test_runner_script_keeps_its_own_version(sandbox) -> None:
    """Django's tests/runtests.py is like this: today's version cannot run in an old checkout."""
    runner = (
        "import sys, os\nsys.path.insert(0, os.getcwd())\nimport {helper}\nimport calc\nassert calc.f() == 1\n"
    )
    sandbox.commit("Good", {"calc.py": "def f(): return 1\n", "run.py": runner.format(helper="old"), "old.py": ""})
    culprit = sandbox.commit("Break it", {"calc.py": "def f(): return 2\n"})
    sandbox.commit("New runner", {"run.py": runner.format(helper="new"), "old.py": None, "new.py": ""})
    with Prover(sandbox.open(), TestSpec("python run.py")) as prover:
        assert prover.prove(culprit).status == "proven"
        assert prover.test_files == ["run.py"]


@pytest.mark.parametrize(
    ("command", "always", "if_missing"),
    [
        ("python repro.py", ["repro.py"], []),  # not committed, so it is the test itself
        ("python run.py tests/test_a.py", ["tests/test_a.py"], ["run.py"]),
        ("python -m unittest tests.test_a.T.test_it", ["tests/test_a.py"], []),
        ("python -m unittest", [], []),
        ("pytest tests", [], []),
    ],
)
def test_which_files_belong_to_the_test(sandbox, command: str, always: list[str], if_missing: list[str]) -> None:
    sandbox.commit("Start", {"run.py": "", "tests/test_a.py": OLD_TEST, "calc.py": ""})
    (sandbox.root / "repro.py").write_text("")
    with Prover(sandbox.open(), TestSpec(command)) as prover:
        assert (list(prover._overlay), list(prover._if_missing)) == (always, if_missing)


def test_credentials_are_not_given_to_the_test(sandbox, tmp_path: Path, monkeypatch) -> None:
    secrets = ("OPENROUTER_API_KEY", "MAIL_PASSWORD", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "DB_PASSWORD")
    for name in secrets:
        monkeypatch.setenv(name, "leaked-value")
    monkeypatch.setenv("HARMLESS", "visible")
    file = tmp_path / "show.py"
    # Only these names, because a report keeps the end of a long output, and Windows has many variables.
    names = [*secrets, "HARMLESS"]
    file.write_text(f"import os\nprint({{n: os.environ.get(n) for n in {names}}})\nraise SystemExit(1)\n")
    sandbox.commit("Start", {"a": "a"})
    with Prover(sandbox.open(), TestSpec("python show.py", (file,), pass_env=("DB_PASSWORD",))) as prover:
        output = prover.reproduce().output
    assert "'HARMLESS': 'visible'" in output
    assert "'DB_PASSWORD': 'leaked-value'" in output  # asked for by name
    assert output.count("leaked-value") == 1


def test_a_test_that_hangs_is_stopped_with_its_children(sandbox, tmp_path: Path) -> None:
    file = tmp_path / "hang.py"
    file.write_text(
        "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    )
    sandbox.commit("Start", {"a": "a"})
    started = time.monotonic()
    with Prover(sandbox.open(), TestSpec("python hang.py", (file,), timeout=1.5)) as prover:
        run = prover.reproduce()
    assert run.outcome == "cannot_run"
    assert "Stopped after 1.5 seconds" in run.output
    assert time.monotonic() - started < 20


def test_commands(sandbox) -> None:
    assert split_command("python -m unittest")[0] == sys.executable
    assert split_command('pytest -q "a b.py"') == [sys.executable, "-m", "pytest", "-q", "a b.py"]
    for bad in ("", "cd x && pytest", "pytest | tee log"):
        with pytest.raises(RepoError):
            split_command(bad)
    sandbox.commit("Start", {"a": "a"})
    with Prover(sandbox.open(), TestSpec("no-such-program-here")) as prover:
        assert prover.reproduce().outcome == "cannot_run"
    with pytest.raises(RepoError, match="no test file"):
        Prover(sandbox.open(), TestSpec("python x.py", (Path("missing.py"),)))


# ---------------------------------------------------------------------- fixes


def fix(find: str, replace: str, path: str = "calc.py") -> list[Edit]:
    return [Edit(path=path, find=find, replace=replace)]


def test_fixes_are_tried_in_the_copy(sandbox, check: TestSpec) -> None:
    history(sandbox, 4, added=1, broken=3)
    sandbox.commit(
        "Add a test suite", {"tests/__init__.py": "", "tests/test_g.py": SUITE, "g.py": "def g(): return 5\n"}
    )
    with Prover(sandbox.open(), check, suite=TestSpec("python -m unittest -q")) as prover:
        good = prover.try_fix(fix("return 2", "return 1"))
        assert good.status == "works"
        assert "+def f(): return 1" in good.patch
        assert "whole test suite" in good.summary
        assert prover.try_fix(fix("return 2", "return 3")).status == "still_fails"
        breaks = [*fix("return 2", "return 1"), *fix("return 5", "return 6", "g.py")]
        assert prover.try_fix(breaks).status == "breaks_other_tests"
        assert prover.try_fix(fix("assert f() == 1", "pass", "check_calc.py")).status == "invalid"
        assert prover.try_fix(fix("return 2", "return 2")).summary == "The edits change nothing."
    with Prover(sandbox.open(), None) as prover:
        assert prover.try_fix(fix("return 2", "return 1")).status == "not_tested"


SUITE = "import unittest, g\nclass T(unittest.TestCase):\n    def test_g(self): self.assertEqual(g.g(), 5)\n"


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (Edit(path="a.py", find="missing", replace="x"), "not in 'a.py'"),
        (Edit(path="a.py", find="x = 1", replace="y"), "occurs 2 times"),
        (Edit(path="a.py", find="", replace="y"), "already exists"),
        (Edit(path="a.py", find="# end", replace="("), "not valid any more"),
        (Edit(path="no.py", find="x", replace="y"), "no file"),
        (Edit(path="../a.py", find="x", replace="y"), "outside"),
        (Edit(path=".git/hooks/post-checkout", find="", replace="echo hi"), "private"),
        (Edit(path=".env", find="", replace="A=1"), "private"),
        (Edit(path="a.py", find="# end", replace="# x\n" * 500), "too big"),
    ],
)
def test_unusable_edits_are_explained(sandbox, edit: Edit, message: str) -> None:
    sandbox.commit("Start", {"a.py": "x = 1\nx = 1\n# end\n"})
    with pytest.raises(EditError, match=message):
        prepare(sandbox.open(), [edit])


def test_edits_keep_windows_line_endings(sandbox) -> None:
    sandbox.commit("Start", {"win.py": b"a = 1\r\nb = 2\r\n", "unix.py": b"a = 1\nb = 2\n"})
    repo = sandbox.open()
    change = [Edit(path=name, find="a = 1\nb", replace="a = 3\nb") for name in ("win.py", "unix.py")]
    write(prepare(repo, change))
    assert (sandbox.root / "win.py").read_bytes() == b"a = 3\r\nb = 2\r\n"
    assert (sandbox.root / "unix.py").read_bytes() == b"a = 3\nb = 2\n"


def test_edits_copied_with_line_numbers_still_work(sandbox) -> None:
    sandbox.commit("Start", {"a.py": "def f():\n    return 2\n"})
    change = [Edit(path="a.py", find="    1| def f():\n    2|     return 2", replace="def f():\n    return 1")]
    write(prepare(sandbox.open(), change))
    assert (sandbox.root / "a.py").read_text() == "def f():\n    return 1\n"


def test_a_fix_can_add_a_file(sandbox) -> None:
    sandbox.commit("Start", {"a.py": "x = 1\n"})
    with Prover(sandbox.open(), None) as prover:
        trial = prover.try_fix([Edit(path="pkg/new.py", find="", replace="y = 2\n")])
    assert "new file mode" in trial.patch
    assert "+y = 2" in trial.patch
