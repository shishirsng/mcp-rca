"""How a case is written down."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from samples import make_case

from reposleuth.evidence import Evidence, Finding
from reposleuth.proof import FixTrial
from reposleuth.report import case_html, load, load_all, save, to_markdown


def test_a_saved_case_can_be_read_again(tmp_path: Path) -> None:
    case = make_case()
    home = save(case, tmp_path)
    assert load(tmp_path, case.id) == case
    assert {file.name for file in home.iterdir()} == {"report.md", "report.html", "report.json", "fix.patch"}
    assert (home / "fix.patch").read_bytes() == case.fix.trial.patch.encode()  # Git needs plain line ends


def test_damaged_reports_are_skipped(tmp_path: Path) -> None:
    for number in ("2", "1", "3"):
        save(make_case(id=number), tmp_path)
    (tmp_path / "2" / "report.json").write_text("{")
    assert [case.id for case in load_all(tmp_path)] == ["1", "3"]
    assert load_all(tmp_path / "missing") == []


def test_reports_are_not_committed_by_accident(sandbox) -> None:
    sandbox.commit("Start", {"a.txt": "a"})
    save(make_case(), sandbox.root / "reports")
    subprocess.run(["git", "add", "--all"], cwd=sandbox.root, check=True)
    assert sandbox.git("status", "--porcelain") == ""


def test_text_from_a_repository_cannot_break_the_report() -> None:
    quote = "```\n<script>alert(1)</script>\n```"
    finding = Finding(
        status="found", root_cause="<b>x</b>", commit="a" * 40, evidence=[Evidence(path="a.md", quote=quote)]
    )
    case = make_case(finding=finding)
    page = case_html(case)
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "&lt;b&gt;x&lt;/b&gt;" in page
    assert "````\n  ```\n  <script>" in to_markdown(case)  # a longer fence, so the block does not end early


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({}, ["Proven: commit aaaaaaaaaaaa broke it", "test passes", "test fails"]),
        (
            {"verdict": "suspected", "proof": None},
            ["Suspected: commit aaaaaaaaaaaa", "no test has confirmed the cause"],
        ),
        ({"verdict": "no_answer", "commit": None}, ["No answer found", "not contain enough evidence"]),
        ({"verdict": "stopped", "note": "No credit."}, ["Stopped before it was finished", "No credit."]),
    ],
)
def test_the_report_says_how_sure_it_is(changes: dict, words: list[str]) -> None:
    case = make_case(**changes)
    for text in (to_markdown(case), case_html(case)):
        assert all(word in text for word in words)


def test_a_fix_that_was_never_tested_is_not_called_tested() -> None:
    case = make_case()
    case.fix.trial = FixTrial(status="not_tested", summary="There is no test to check it with.")
    assert not case.fixed
    assert case.fix_text.startswith("Not tested.")
