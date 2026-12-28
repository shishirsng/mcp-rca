"""What the agent hands in, and the check that it is not made up.

A model can sound sure and still be wrong, or quote a line that does not exist.
So before anyone sees a finding, plain code looks up the commit, the files and
every quote in the repository. No model takes part in this step.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from reposleuth.gitrepo import SHORT, GitRepo, RepoError

NO_COMMIT = {"", "unknown", "none", "null", "n/a", "na"}


class Evidence(BaseModel):
    path: str = ""
    quote: str
    why: str = ""
    found_in: Literal["", "commit", "code"] = ""  # filled in by the check, never by the model


class Finding(BaseModel):
    """The agent's answer. Models are sloppy with formats, so near misses are accepted."""

    status: Literal["found", "insufficient_evidence"] = "insufficient_evidence"
    root_cause: str = ""
    commit: str = ""
    files: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    fix_idea: str = ""
    missing: str = ""

    @model_validator(mode="before")
    @classmethod
    def _tolerant(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = {key: value for key, value in data.items() if value is not None}
        commit = str(data.get("commit", "")).strip().strip("`")
        data["commit"] = "" if commit.lower() in NO_COMMIT else commit
        if data.get("status") not in ("found", "insufficient_evidence"):
            data["status"] = "found" if data["commit"] else "insufficient_evidence"
        return data

    @field_validator("files", mode="before")
    @classmethod
    def _files(cls, value: Any) -> Any:
        value = _from_json(value)
        return [value] if isinstance(value, str) else [str(item) for item in value or []]

    @field_validator("evidence", mode="before")
    @classmethod
    def _evidence(cls, value: Any) -> Any:
        value = _from_json(value)
        items = value if isinstance(value, list) else [value]
        return [{"quote": item} if isinstance(item, str) else item for item in items if item]


class EvidenceCheck(BaseModel):
    ok: bool
    finding: Finding
    problems: list[str] = []


SUBMIT_FINDING = {
    "type": "function",
    "function": {
        "name": "submit_finding",
        "description": "Finish the investigation and hand in the result. Call it once, when you are done.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["found", "insufficient_evidence"],
                    "description": "'found' only if a commit in this repository explains the whole symptom.",
                },
                "root_cause": {
                    "type": "string",
                    "description": "What is wrong and how it leads to the symptom. Plain words, 1 to 3 sentences.",
                },
                "commit": {
                    "type": "string",
                    "description": "Hash of the commit that introduced the fault, as a tool showed it. "
                    "Empty if there is none.",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The files in which that commit introduced the fault.",
                },
                "evidence": {
                    "type": "array",
                    "description": "2 to 4 exact quotes. At least one must be a line which that commit changed.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "quote": {
                                "type": "string",
                                "description": "Copied exactly, without line numbers.",
                            },
                            "why": {"type": "string", "description": "What it shows, in a few words."},
                        },
                        "required": ["path", "quote", "why"],
                    },
                },
                "fix_idea": {"type": "string", "description": "The smallest change that would fix it."},
                "missing": {
                    "type": "string",
                    "description": "With insufficient_evidence: what you looked for and what was missing.",
                },
            },
            "required": ["status", "root_cause", "commit", "files", "evidence"],
        },
    },
}


def check_finding(repo: GitRepo, finding: Finding) -> EvidenceCheck:
    """Look up everything the finding claims. Problems are written for the model to act on."""
    finding = finding.model_copy(deep=True)
    if finding.status == "insufficient_evidence":
        finding.commit = ""
        return EvidenceCheck(ok=True, finding=finding)
    if not finding.commit:
        return _failed(finding, "You wrote status 'found' but gave no commit hash.")
    try:
        sha = repo.resolve(finding.commit)
    except RepoError as error:
        finding.commit = ""
        return _failed(finding, str(error))
    if not repo.is_in_history(sha):
        finding.commit = ""
        return _failed(finding, f"Commit {sha[:SHORT]} is not part of the current branch.")
    finding.commit = sha

    problems = []
    changed = repo.files_changed(sha)
    if not {_plain(name) for name in finding.files} & {_plain(name) for name in changed}:
        listed = ", ".join(changed[:8]) or "no files"
        problems.append(
            f"Commit {sha[:SHORT]} did not change any file that you named. It changed: {listed}. "
            "Name the commit that introduced the fault."
        )

    diff = _strip_markers(repo.diff_text(sha))
    for item in finding.evidence:
        if _contains(diff, item.quote):
            item.found_in = "commit"
        elif any(_contains(text, item.quote) for text in _versions(repo, item.path, sha)):
            item.found_in = "code"
    if not any(item.found_in == "commit" for item in finding.evidence):
        problems.append(
            f"None of your quotes occur in what commit {sha[:SHORT]} changed. "
            "Quote a line from its diff, exactly as git_show prints it."
        )
        made_up = [item.quote[:80] for item in finding.evidence if not item.found_in]
        if made_up:
            problems.append(f"These quotes are nowhere in the files you named: {made_up}")
    return EvidenceCheck(ok=not problems, finding=finding, problems=problems)


def parse_text_answer(text: str, keys: set[str]) -> dict[str, Any] | None:
    """Find a JSON object with one of these keys in a plain text reply."""
    candidates = re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and keys & data.keys():
            return data
    return None


# ---------------------------------------------------------------------- helpers


def _failed(finding: Finding, problem: str) -> EvidenceCheck:
    return EvidenceCheck(ok=False, finding=finding, problems=[problem])


def _from_json(value: Any) -> Any:
    """Some models send a list as a string that contains JSON."""
    if isinstance(value, str) and value.lstrip().startswith(("[", "{")):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _plain(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./").split(":")[0].strip().lower()


def _versions(repo: GitRepo, path: str, sha: str) -> list[str]:
    """The file as it is now, at the commit, and just before it."""
    texts = []
    for ref in ("", sha, f"{sha}^1"):
        try:
            texts.append(repo.file_text(path.split(":")[0], ref))
        except RepoError:
            continue
    return texts


# Line numbers and hashes that the tools print in front of a line.
_PREFIX = re.compile(r"^\s*(?:[0-9a-f]{12}\s+)?\d+\| ?|^[\w./\\-]+:\d+: ")


def _strip_markers(diff: str) -> str:
    return "\n".join(line[1:] if line[:1] in "+- " else line for line in diff.split("\n"))


def _squash(text: str) -> str:
    return " ".join(text.split())


def _contains(text: str, quote: str) -> bool:
    """True if the quote is in the text, apart from spacing and the marks that the tools add."""
    haystack = _squash(text)
    lines = [_PREFIX.sub("", line) for line in quote.split("\n")]
    for variant in (lines, [re.sub(r"^\s*[+-](?![+-])", "", line) for line in lines]):
        parts = [_squash(part) for part in re.split(r"\.{3}|…", "\n".join(variant))]
        parts = [part for part in parts if part]
        if sum(len(part.replace(" ", "")) for part in parts) >= 6 and all(part in haystack for part in parts):
            return True
    return False
