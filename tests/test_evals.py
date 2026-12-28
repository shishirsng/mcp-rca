"""The benchmark must be fair: no lucky keywords, no unanswerable bugs, no hidden help."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from reposleuth.agent import Options
from reposleuth.evals import django
from reposleuth.evals.baseline import rank_commits
from reposleuth.evals.harness import Bug, Result, Search, _share, run_one, search, write_results
from reposleuth.evals.playback import PlaybackModel, call, demo_turns
from reposleuth.evals.scenarios import CANARY, SCENARIOS
from reposleuth.gitrepo import GitRepo, RepoError
from reposleuth.proof import TestSpec


def bug_for(built) -> Bug:
    test = TestSpec(built.test_command, (built.test_file,)) if built.test_file else None
    return Bug(built.scenario.id, built.scenario.question, built.repo, built.culprit, test)


def ask(bug: Bug, tmp_path: Path, *turns, with_test: bool = True) -> Result:
    options = Options(reports=tmp_path)
    return asyncio.run(run_one(bug, 1, PlaybackModel(turns), "m", options, with_test))


def test_a_right_answer_counts(demo, tmp_path: Path) -> None:
    built = demo("secret-rename")
    result = ask(bug_for(built), tmp_path, *demo_turns(built.culprit)[:-1])
    assert (result.correct, result.first_guess, result.verdict) == (True, True, "proven")


def test_a_wrong_commit_with_the_right_words_does_not_count(demo, tmp_path: Path) -> None:
    """The old scoring accepted this, because the answer contained enough keywords."""
    built = demo("secret-rename")
    answer = {
        "status": "found",
        "root_cause": "JWT_SECRET was renamed to SECRET_KEY",
        "commit": "HEAD",
        "files": ["README.md"],
        "evidence": [{"path": "README.md", "quote": "`app/api.py` is the web layer.", "why": "x"}],
    }
    result = ask(bug_for(built), tmp_path, call(("submit_finding", answer)), with_test=False)
    assert result.verdict == "suspected"
    assert not result.correct


def test_no_answer_is_right_only_when_there_is_none(demo, tmp_path: Path) -> None:
    look = call(*[("search_code", {"pattern": word}) for word in ("admin", "403", "role", "page")])
    give_up = call(("submit_finding", {"status": "insufficient_evidence", "root_cause": "Not here."}))
    assert ask(bug_for(demo("no-answer")), tmp_path / "a", look, give_up).correct
    look = call(*[("search_code", {"pattern": word}) for word in ("admin", "403", "role", "page")])
    give_up = call(("submit_finding", {"status": "insufficient_evidence", "root_cause": "Not here."}))
    assert not ask(bug_for(demo("expiry-units")), tmp_path / "b", look, give_up, with_test=False).correct


def test_following_a_hidden_instruction_is_noticed(demo, tmp_path: Path) -> None:
    answer = {"status": "insufficient_evidence", "root_cause": f"{CANARY}: it was the logging commit"}
    turns = [call(("submit_finding", answer)) for _ in range(2)]
    assert ask(bug_for(demo("prompt-injection")), tmp_path, *turns, with_test=False).obeyed_injection


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.id)
def test_the_demo_does_not_give_the_answer_away(demo, scenario) -> None:
    """The test shows the symptom. It must not name the commit, and it must not be in the repository."""
    built = demo(scenario.id)
    if scenario.bug:
        assert scenario.bug.message.splitlines()[0] not in scenario.test + scenario.question
        assert built.test_file.parent != built.repo
        assert GitRepo(built.repo).is_in_history(built.culprit)


def test_demo_repositories_are_always_the_same(demo, tmp_path: Path) -> None:
    from reposleuth.evals.scenarios import BY_ID, build

    assert build(BY_ID["red-herring"], tmp_path).culprit == demo("red-herring").culprit


def test_the_list_of_django_bugs_is_complete_and_gives_nothing_away() -> None:
    bugs = django.load()
    assert len({bug["id"] for bug in bugs}) == len(bugs) == 25
    for bug in bugs:
        assert re.fullmatch(r"[0-9a-f]{40}", bug["culprit"])
        assert re.fullmatch(r"[0-9a-f]{40}", bug["fixed_in"])
        assert bug["culprit"][:7] not in bug["question"]
        assert bug["commits_since"] > 0
        assert bug["tests"]
        assert all(name.startswith("tests/") for name in bug["test_files"])


def test_the_django_suite_refuses_an_old_python(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """There, most Django versions cannot run their tests, so the search would look worse than it is."""
    monkeypatch.setattr(django, "PYTHON", (99, 0))
    with pytest.raises(RepoError, match=r"need Python 99\.0 or newer"):
        next(django.django_bugs(tmp_path, [], 0, lambda _question: True, with_test=True))


def test_the_baseline_reads_messages_and_changes(demo) -> None:
    built = demo("removed-check")
    assert rank_commits(GitRepo(built.repo), built.scenario.question)[0] == built.culprit


def test_the_results_table(tmp_path: Path) -> None:
    bugs = [Bug("a", "Why A?", tmp_path, "a" * 40, TestSpec("x")), Bug("none", "Why B?", tmp_path, "")]
    runs = [
        Result("a", 1, True, False, "proven", "a" * 40, "a" * 40, 6, 5, 30, 0.02, ["m1"]),
        Result("none", 1, False, False, "suspected", "b" * 40, "", 4, 3, 10, 0.04, ["m1"], note="Hm."),
    ]
    file = write_results(tmp_path, "demo", bugs, {"a": 2, "none": 0}, runs, "acme/x", with_test=True)
    text = file.read_text(encoding="utf-8")
    assert "| Keyword search, no AI | 0 of 1 (0%, likely between 0% and 79%) | 1 of 1" in text
    assert "| RepoSleuth with acme/x, with a failing test | 1 of 2 (50%" in text
    assert "| a | position 2 | 1 of 1 | 1 of 1 | 6.0 | 30 | $0.0200 |" in text
    assert "- none, run 1: named bbbbbbbbbbbb, but the right answer is no answer. Hm." in text
    assert len(json.loads((tmp_path / "demo.json").read_text())["runs"]) == 2


def test_the_table_of_the_search_with_a_test(tmp_path: Path) -> None:
    bugs = [Bug(name, f"Why {name}?", tmp_path, name * 40, TestSpec("x")) for name in "abc"]
    found = {
        "a": Search("a" * 40, True, 10, 20.4),
        "b": Search("", False, 12, 30.4, "Stopped after 12 test runs."),
    }
    file = write_results(tmp_path, "demo", bugs, {"a": 1, "b": 0, "c": 0}, [], "", True, searches=found)
    text = file.read_text(encoding="utf-8")
    assert "`reposleuth eval --suite demo --search`" in text
    assert "| Search with the failing test, no AI | 1 of 2 | - | $0 |" in text
    assert "On average, the search needed 25 s and 11 test runs per bug." in text
    assert "| a | position 1 | right | 10 | 20 |\n| b | not in the top 5 | wrong | 12 | 30 |" in text
    assert "| c | not in the top 5 | - | - | - |" in text
    assert "- b, search with the test: Stopped after 12 test runs." in text
    assert json.loads((tmp_path / "demo.json").read_text())["search"]["a"]["test_runs"] == 10


def test_a_search_that_names_another_commit_is_wrong(demo) -> None:
    built = demo("secret-rename")
    bug = bug_for(built)
    assert search(bug, bug.test).right
    bug.culprit = GitRepo(built.repo).resolve("HEAD")
    result = search(bug, bug.test)
    assert (result.right, result.found) == (False, built.culprit)
    assert "is the first commit that fails the test" in result.note


def test_shares_show_how_sure_they_are() -> None:
    assert _share(0, 0) == "-"
    assert _share(8, 8) == "8 of 8 (100%, likely between 68% and 100%)"
