"""The result of an investigation, and how it is written down.

One case becomes a folder with report.md, report.html, report.json and, if there
is a fix, fix.patch. The same HTML is the body of the email.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from reposleuth.edits import Edit
from reposleuth.evidence import Finding
from reposleuth.gitrepo import SHORT
from reposleuth.llm import Usage
from reposleuth.proof import Bisection, FixTrial, Proof

Verdict = Literal["proven", "suspected", "no_answer", "not_reproduced", "stopped"]


class CommitInfo(BaseModel):
    sha: str
    date: str
    author: str
    subject: str


class Fix(BaseModel):
    explanation: str
    edits: list[Edit]
    trial: FixTrial
    applied: bool = False
    note: str = ""


class Case(BaseModel):
    """Everything there is to know about one investigation."""

    id: str
    created: str
    question: str
    repo: str
    head: str
    model: str
    verdict: Verdict
    finding: Finding | None = None
    commit: CommitInfo | None = None
    explained: bool = True  # False if the test names a commit that the model could not explain
    proof: Proof | None = None
    bisection: Bisection | None = None
    test: str = ""
    fix: Fix | None = None
    usage: Usage = Usage()
    seconds: float = 0
    note: str = ""

    @property
    def fixed(self) -> bool:
        return self.fix is not None and self.fix.trial.status == "works"

    @property
    def headline(self) -> str:
        commit = f"commit {self.commit.sha[:SHORT]}" if self.commit else "a commit"
        return {
            "proven": f"Proven: {commit} broke it",
            "suspected": f"Suspected: {commit}",
            "no_answer": "No answer found",
            "not_reproduced": "Your test does not show the bug",
            "stopped": "Stopped before it was finished",
        }[self.verdict]

    @property
    def verdict_text(self) -> str:
        if self.verdict == "proven" and self.bisection and not (self.finding and self.finding.root_cause):
            return (
                "A search through the history with your test found this commit, without AI: the test passes just "
                "before it and fails right after it."
            )
        if self.verdict == "proven" and self.bisection:
            return (
                "The first suspect was wrong. A search through the history with your test found this commit: "
                "the test passes just before it and fails right after it."
            )
        return {
            "proven": "Your test passes just before this commit and fails right after it.",
            "suspected": "The evidence was checked against the repository, but no test has confirmed the cause.",
            "no_answer": "The repository does not contain enough evidence to name a commit.",
            "not_reproduced": "It passes on the current code. Change it so that it fails while the bug is there.",
            "stopped": self.note,
        }[self.verdict]

    @property
    def fix_text(self) -> str:
        if self.fix is None:
            return ""
        state = {
            "works": "Tested in a separate copy: " + self.fix.trial.summary,
            "not_tested": "Not tested. " + self.fix.trial.summary,
        }.get(self.fix.trial.status, "No working fix. The last attempt: " + self.fix.trial.summary)
        if self.fix.applied:
            return state + " You approved it, and it is now in your files. It is not committed."
        return f"{state} {self.fix.note}".strip()


# ---------------------------------------------------------------------- saving and loading


def save(case: Case, folder: Path) -> Path:
    """Write the case into its own folder and return that folder."""
    home = folder / case.id
    home.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# Reports stay on this computer.\n*\n", encoding="utf-8")
    (home / "report.json").write_text(case.model_dump_json(indent=2), encoding="utf-8")
    (home / "report.md").write_text(to_markdown(case), encoding="utf-8")
    (home / "report.html").write_text(page(case.headline, case_html(case)), encoding="utf-8")
    if case.fix and case.fix.trial.patch:
        (home / "fix.patch").write_text(case.fix.trial.patch, encoding="utf-8", newline="\n")
    return home


def load(folder: Path, case_id: str) -> Case:
    return Case.model_validate_json((folder / case_id / "report.json").read_text(encoding="utf-8"))


def load_all(folder: Path) -> list[Case]:
    """Every saved case, oldest first. Damaged reports are skipped."""
    cases = []
    for file in sorted(folder.glob("*/report.json")):
        try:
            cases.append(Case.model_validate_json(file.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return cases


# ---------------------------------------------------------------------- markdown


def to_markdown(case: Case) -> str:
    out = [f"# {case.headline}", "", f"> {case.question}", "", case.verdict_text, ""]
    if case.note and case.verdict != "stopped":
        out += [case.note, ""]
    if case.finding and case.finding.root_cause:
        out += [f"## {_title(case)}", "", case.finding.root_cause, ""]
        if case.finding.missing and case.verdict == "no_answer":
            out += [f"What was missing: {case.finding.missing}", ""]
    if case.commit:
        c = case.commit
        out += ["## The commit", "", f"`{c.sha}`", "", f"{c.date}, {c.author}: {c.subject}", ""]
    if case.finding and case.finding.evidence:
        out += ["## Evidence", ""]
        for item in case.finding.evidence:
            place = {"commit": "changed by this commit", "code": "in the code"}.get(
                item.found_in, "NOT FOUND in the repository"
            )
            out += [f"- {item.why or 'Quote'} (`{item.path}`, {place})", "", _fence(item.quote, "  "), ""]
    if case.proof and case.proof.before and case.proof.after:
        out += ["## Proof", "", f"Test: `{case.test}`", "", "| Version | Result |", "| --- | --- |"]
        out += [f"| Just before the commit | {_word(case.proof.before.outcome)} |"]
        out += [f"| Right after the commit | {_word(case.proof.after.outcome)} |", ""]
    if case.fix:
        out += ["## The fix", "", case.fix.explanation, "", case.fix_text, ""]
        if case.fix.trial.patch:
            out += [_fence(case.fix.trial.patch, "", "diff"), ""]
    out += ["---", "", footer(case), ""]
    return "\n".join(out)


def _title(case: Case) -> str:
    if case.verdict == "no_answer":
        return "What was found out"
    return "What is wrong" if case.explained else "The model's explanation (it does not match this commit)"


def footer(case: Case) -> str:
    u = case.usage
    cost = "no cost" if not u.model_calls else "cost not reported" if u.cost_usd is None else f"${u.cost_usd:.4f}"
    who = ", ".join(u.models) or case.model
    return (
        f"{case.repo} at {case.head[:SHORT]}. {u.model_calls} model calls, {u.tool_calls} tool calls, "
        f"{case.seconds:.0f} s, {cost}. Model: {who}. Case {case.id}."
    )


def _fence(text: str, indent: str, language: str = "") -> str:
    ticks = "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    body = "\n".join(indent + line for line in text.rstrip("\n").split("\n"))
    return f"{indent}{ticks}{language}\n{body}\n{indent}{ticks}"


def _word(outcome: str) -> str:
    return {
        "passes": "test passes",
        "fails": "test fails",
        "other_failure": "test fails for another reason",
        "cannot_run": "test cannot run",
    }[outcome]


# ---------------------------------------------------------------------- HTML, with styles inline for mail programs

SANS = "font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
MONO = "font-family:Consolas,Menlo,'DejaVu Sans Mono',monospace;font-size:13px;line-height:1.5"
INK, MUTED, LINE = "#1c1f24", "#5b6470", "#dfe3e8"
COLORS = {"proven": "#1a7f4b", "suspected": "#9a6700", "stopped": "#b3372b"}


def page(title: str, body: str) -> str:
    return (
        f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title></head>'
        f'<body style="margin:0;padding:24px 12px;background:#f4f5f7;color:{INK};{SANS};font-size:15px;line-height:1.55">'
        f'<div style="max-width:680px;margin:0 auto;background:#ffffff;border:1px solid {LINE};border-radius:8px;'
        f'padding:28px 28px 20px">{body}</div></body></html>\n'
    )


def case_html(case: Case) -> str:
    e = html.escape
    color = COLORS.get(case.verdict, MUTED)
    out = [
        f'<div style="border-left:4px solid {color};padding:2px 0 2px 16px;margin-bottom:22px">',
        f'<div style="font-size:21px;font-weight:650;line-height:1.3;color:{color}">{e(case.headline)}</div>',
        f'<div style="margin-top:4px">{e(case.verdict_text)}</div></div>',
        f'<p style="margin:0 0 6px;color:{MUTED}">The question</p><p style="margin:0 0 20px">{e(case.question)}</p>',
    ]
    if case.note and case.verdict != "stopped":
        out.append(_p(case.note))
    if case.finding and case.finding.root_cause:
        out += [
            _h(_title(case)),
            _p(case.finding.root_cause),
        ]
        if case.finding.missing and case.verdict == "no_answer":
            out.append(_p("What was missing: " + case.finding.missing))
    if case.commit:
        c = case.commit
        out += [_h("The commit"), f'<p style="margin:0 0 16px"><b>{e(c.subject)}</b><br>{e(c.date)}, {e(c.author)}<br>'
                f'<span style="{MONO};color:{MUTED}">{e(c.sha)}</span></p>']  # fmt: skip
    if case.proof and case.proof.before and case.proof.after:
        out += [_h("Proof"), _proof_table(case)]
    if case.finding and case.finding.evidence:
        out.append(_h("Evidence"))
        for item in case.finding.evidence:
            place = {"commit": "changed by this commit", "code": "in the code"}.get(item.found_in, "not found")
            out.append(f'<p style="margin:0 0 4px">{e(item.why or "Quote")} '
                       f'<span style="color:{MUTED}">({e(item.path)}, {place})</span></p>{_pre(item.quote)}')  # fmt: skip
    if case.fix:
        out += [_h("The fix"), _p(case.fix.explanation), _p(case.fix_text)]
        if case.fix.trial.patch:
            out.append(_diff(case.fix.trial.patch))
    out.append(f'<p style="margin:24px 0 0;padding-top:14px;border-top:1px solid {LINE};color:{MUTED};font-size:13px">'
               f"{e(footer(case))}</p>")  # fmt: skip
    return "\n".join(out)


def digest_html(cases: Sequence[Case]) -> str:
    """All fixes in one page."""
    count = len(cases)
    out = [
        f'<div style="font-size:21px;font-weight:650;margin-bottom:4px">{count} tested fix{"es" if count != 1 else ""}</div>',
        _p("Each one was tried in a separate copy of the repository, where the failing test then passed."),
    ]
    for case in cases:
        date = _date(case.created)
        applied = "in your files, not committed" if case.fix and case.fix.applied else "not applied yet"
        out += [
            f'<div style="border-top:1px solid {LINE};padding-top:18px;margin-top:18px">'
            f'<div style="font-weight:650;font-size:16px">{html.escape(case.question)}</div>'
            f'<div style="color:{MUTED};font-size:13px;margin:2px 0 10px">{html.escape(case.repo)}, {date}, {applied}</div>',
            _p(case.finding.root_cause if case.finding else ""),
            _p(f"Caused by {case.commit.sha[:SHORT]}: {case.commit.subject}" if case.commit else ""),
            _p(case.fix.explanation if case.fix else ""),
            _diff(case.fix.trial.patch) if case.fix else "",
            "</div>",
        ]
    return "\n".join(out)


def digest_text(cases: Sequence[Case]) -> str:
    blocks = []
    for case in cases:
        commit = f"Caused by {case.commit.sha[:SHORT]}: {case.commit.subject}" if case.commit else ""
        fix = f"Fix: {case.fix.explanation}\n\n{case.fix.trial.patch}" if case.fix else ""
        blocks.append(f"{case.question}\n{case.repo}, {_date(case.created)}\n{commit}\n{fix}")
    return ("\n" + "-" * 60 + "\n\n").join(blocks)


def markdown_html(text: str) -> str:
    """Headings, lists, paragraphs, bold and code. Enough for the changelog, not a full converter."""
    out: list[str] = []
    items: list[str] = []
    prose: list[str] = []

    def inline(line: str) -> str:
        line = html.escape(line, quote=False)
        line = re.sub(r"`([^`]+)`", rf'<code style="{MONO}">\1</code>', line)
        return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)

    def flush() -> None:
        if items:
            rows = "".join(f'<li style="margin-bottom:6px">{inline(item)}</li>' for item in items)
            out.append(f'<ul style="margin:0 0 16px;padding-left:20px">{rows}</ul>')
        if prose:
            out.append(_p(" ".join(prose), inline))
        items.clear()
        prose.clear()

    for line in [*text.strip().split("\n"), ""]:
        if line.startswith("#"):
            flush()
            size = "21px" if line.startswith("## ") else "16px"
            title = inline(line.lstrip("# "))
            out.append(f'<div style="font-weight:650;font-size:{size};margin:18px 0 8px">{title}</div>')
        elif line.startswith("- "):
            if prose:
                flush()
            items.append(line[2:])
        elif not line.strip():
            flush()
        elif items:
            items[-1] += " " + line.strip()
        else:
            prose.append(line.strip())
    return "\n".join(out)


def _h(text: str) -> str:
    return f'<h2 style="font-size:15px;font-weight:650;margin:22px 0 8px">{html.escape(text)}</h2>'


def _p(text: str, render=html.escape) -> str:
    return f'<p style="margin:0 0 14px">{render(text)}</p>' if text else ""


def _pre(text: str) -> str:
    return (
        f'<pre style="{MONO};margin:0 0 16px;padding:10px 12px;background:#f6f7f9;border:1px solid {LINE};'
        f'border-radius:6px;white-space:pre-wrap;word-break:break-word">{html.escape(text)}</pre>'
    )


def _diff(patch: str, limit: int = 160) -> str:
    rows = []
    lines = patch.rstrip("\n").split("\n")
    for line in lines[:limit]:
        style = "white-space:pre-wrap;word-break:break-word;padding:0 12px;"
        if line.startswith("+") and not line.startswith("+++"):
            style += "background:#e6f6ec;"
        elif line.startswith("-") and not line.startswith("---"):
            style += "background:#fdeceb;"
        elif line.startswith(("@@", "diff ", "index ", "+++", "---")):
            style += f"color:{MUTED};"
        rows.append(f'<div style="{style}">{html.escape(line) or "&nbsp;"}</div>')
    if len(lines) > limit:
        rows.append(
            f'<div style="padding:0 12px;color:{MUTED}">... {len(lines) - limit} more lines in fix.patch</div>'
        )
    return (
        f'<div style="{MONO};margin:0 0 16px;padding:10px 0;border:1px solid {LINE};border-radius:6px;'
        f'background:#ffffff">{"".join(rows)}</div>'
    )


def _proof_table(case: Case) -> str:
    cell = f'style="padding:7px 10px;border:1px solid {LINE};text-align:left"'
    assert case.proof  # noqa: S101
    rows = [("Just before the commit", case.proof.before), ("Right after the commit", case.proof.after)]
    if case.fix and case.fix.trial.run and case.fix.trial.status == "works":
        rows.append(("Current code with the fix", case.fix.trial.run))
    body = "".join(
        f"<tr><td {cell}>{name}</td><td {cell}>{_word(run.outcome)}</td></tr>" for name, run in rows if run
    )
    return (
        f'<p style="margin:0 0 8px">Test: <code style="{MONO}">{html.escape(case.test)}</code></p>'
        f'<table style="border-collapse:collapse;margin:0 0 16px;font-size:14px">'
        f"<tr><th {cell}>Version</th><th {cell}>Result</th></tr>{body}</table>"
    )


def _date(created: str) -> str:
    try:
        return datetime.fromisoformat(created).strftime("%d %b %Y")
    except ValueError:
        return created
