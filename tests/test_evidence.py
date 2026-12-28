"""The check that a finding is not made up: strict about facts, relaxed about formats."""

from __future__ import annotations

import json
from typing import Any

import pytest

from reposleuth.evidence import Finding, check_finding, parse_text_answer
from reposleuth.gitrepo import GitRepo

BEFORE = "def total(items):\n    delivery = 450\n    return sum(items) + delivery\n"
AFTER = "def total(items):\n    return sum(items)\n"


@pytest.fixture
def culprit(sandbox) -> str:
    """The commit that dropped the delivery fee. A harmless one comes after it."""
    sandbox.commit("Start", {"shop.py": BEFORE, "README.md": "A shop.\n"})
    sha = sandbox.commit("Tidy up", {"shop.py": AFTER})
    sandbox.commit("Describe the shop", {"README.md": "A small shop.\n"})
    return sha


def finding(commit: str, *quotes: str, **changes: Any) -> Finding:
    evidence = [{"path": "shop.py", "quote": quote, "why": "x"} for quote in quotes]
    data = {
        "status": "found",
        "root_cause": "No fee.",
        "commit": commit,
        "files": ["shop.py"],
        "evidence": evidence,
    }
    return Finding.model_validate(data | changes)


def test_real_evidence_is_accepted(sandbox, culprit: str) -> None:
    check = check_finding(
        sandbox.open(), finding(culprit[:10], "return sum(items) + delivery", "def total(items):")
    )
    assert check.ok
    assert check.finding.commit == culprit  # always the full hash from here on
    assert [item.found_in for item in check.finding.evidence] == ["commit", "commit"]


@pytest.mark.parametrize(
    "quote",
    [
        "-    return sum(items) + delivery",  # copied from a diff
        "    3|     return sum(items) + delivery",  # copied with the line number
        "shop.py:3: return sum(items) + delivery",  # copied from a search
        "delivery = 450 ... return sum(items) + delivery",  # shortened
        "return   sum(items)\n    + delivery",  # different spaces
    ],
)
def test_quotes_may_look_different(sandbox, culprit: str, quote: str) -> None:
    assert check_finding(sandbox.open(), finding(culprit, quote)).ok


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"commit": "deadbeef1234"}, "There is no commit 'deadbeef1234'"),
        ({"commit": ""}, "gave no commit hash"),
        ({"commit": "HEAD"}, "did not change any file that you named. It changed: README.md"),
        (
            {"evidence": [{"path": "shop.py", "quote": "return sum(items) * 1.19"}]},
            "nowhere in the files you named",
        ),
        ({"evidence": []}, "None of your quotes"),
    ],
)
def test_made_up_evidence_is_refused(sandbox, culprit: str, change: dict[str, Any], problem: str) -> None:
    good = finding(culprit, "return sum(items) + delivery").model_dump()
    check = check_finding(sandbox.open(), Finding.model_validate(good | change))
    assert not check.ok
    assert problem in " ".join(check.problems)


def test_a_commit_from_another_branch_is_refused(sandbox, culprit: str) -> None:
    sandbox.git("checkout", "--quiet", "-b", "side")
    elsewhere = sandbox.commit("Never merged", {"shop.py": BEFORE})
    sandbox.git("checkout", "--quiet", "main")
    check = check_finding(sandbox.open(), finding(elsewhere, "return sum(items) + delivery"))
    assert "not part of the current branch" in check.problems[0]


def test_no_answer_needs_no_evidence(sandbox, culprit: str) -> None:
    check = check_finding(sandbox.open(), finding(culprit, status="insufficient_evidence"))
    assert check.ok
    assert check.finding.commit == ""


def test_sloppy_formats_are_understood(sandbox, culprit: str) -> None:
    quotes = json.dumps([{"path": "shop.py", "quote": "return sum(items) + delivery"}])
    sloppy = finding(f"`{culprit[:8]}`", status=None, files="./shop.py", evidence=quotes)
    assert sloppy.status == "found"
    assert check_finding(sandbox.open(), sloppy).ok
    assert finding("unknown", status="maybe").status == "insufficient_evidence"


def test_answers_inside_plain_text() -> None:
    keys = {"root_cause"}
    assert parse_text_answer('Sure:\n```json\n{"root_cause": "x"}\n```\nDone.', keys) == {"root_cause": "x"}
    assert parse_text_answer('I think {"root_cause": "y"} fits.', keys) == {"root_cause": "y"}
    assert parse_text_answer('{"something": "else"}', keys) is None
    assert parse_text_answer("No idea.", keys) is None


def test_nothing_is_written_while_checking(sandbox, culprit: str) -> None:
    before = sandbox.git("status", "--porcelain"), sandbox.git("rev-parse", "HEAD")
    check_finding(GitRepo(sandbox.root), finding(culprit, "return sum(items) + delivery"))
    assert (sandbox.git("status", "--porcelain"), sandbox.git("rev-parse", "HEAD")) == before
