"""A finished case, for the tests of the reports and the emails."""

from __future__ import annotations

from reposleuth.edits import Edit
from reposleuth.evidence import Evidence, Finding
from reposleuth.proof import FixTrial, Proof, TestRun
from reposleuth.report import Case, CommitInfo, Fix


def make_case(**changes) -> Case:
    sha = "a" * 40
    patch = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1 < 2\n+x = 2\n"
    fix = Fix(
        explanation="Use the right number.",
        edits=[Edit(path="app.py", find="1", replace="2")],
        trial=FixTrial(status="works", summary="The failing test passes with the fix.", patch=patch,
                       run=TestRun(commit="fix", outcome="passes", seconds=1)),
    )  # fmt: skip
    data = {
        "id": "20260101-120000-000", "created": "2026-01-01T12:00:00+05:30", "question": "Why is x <wrong>?",
        "repo": "shop", "head": "b" * 40, "model": "test", "verdict": "proven", "test": "pytest -q t.py", "fix": fix,
        "commit": CommitInfo(sha=sha, date="2025-12-31", author="Ann", subject="Tidy up & clean"),
        "finding": Finding(status="found", root_cause="x was set to 1.", commit=sha, files=["app.py"],
                           evidence=[Evidence(path="app.py", quote="x = 1 < 2", why="wrong", found_in="commit")]),
        "proof": Proof(status="proven", commit=sha, summary="ok", before=TestRun(commit="c", outcome="passes", seconds=1),
                       after=TestRun(commit=sha, outcome="fails", seconds=1)),
    }  # fmt: skip
    return Case(**(data | changes))
