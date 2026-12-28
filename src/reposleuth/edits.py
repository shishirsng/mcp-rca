"""Small, exact text edits: how a proposed fix is written down and applied.

A model does not write files and does not run commands. It hands over a list of
"replace this text with that text" edits. They are checked here, tried in a
separate copy, and only then offered to you.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Collection, Sequence
from pathlib import Path

from pydantic import BaseModel

from reposleuth.gitrepo import GitRepo, RepoError

MAX_FILES = 10
MAX_CHANGED_LINES = 300


class Edit(BaseModel):
    """Replace ``find`` (which must occur exactly once) with ``replace``."""

    path: str
    find: str
    replace: str


class EditError(Exception):
    """The edits cannot be used. The message says why, so that the model can correct them."""


def prepare(repo: GitRepo, edits: Sequence[Edit], keep: Collection[str] = ()) -> dict[Path, bytes]:
    """Work out the new content of every file, without writing anything.

    ``keep`` names files that a fix must not touch, such as the test that proves it.
    """
    if not edits:
        raise EditError("There are no edits.")
    texts: dict[Path, str] = {}
    windows: dict[Path, bool] = {}
    changed = 0
    for edit in edits:
        try:
            clean, full = repo.locate(edit.path)
        except RepoError as error:
            raise EditError(str(error)) from None
        if clean in keep:
            raise EditError(f"'{clean}' is the test that shows the bug. Fix the code, not the test.")
        if full not in texts:
            texts[full], windows[full] = _load(full, edit)
        texts[full] = _replace(texts[full], edit, clean)
        changed += max(edit.find.count("\n"), edit.replace.count("\n")) + 1
    if len(texts) > MAX_FILES or changed > MAX_CHANGED_LINES:
        raise EditError(f"The fix is too big ({len(texts)} files, about {changed} lines). Make it smaller.")

    result = {}
    for full, text in texts.items():
        _check_syntax(full, text)
        result[full] = (text.replace("\n", "\r\n") if windows[full] else text).encode()
    return result


def write(files: dict[Path, bytes]) -> None:
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _load(path: Path, edit: Edit) -> tuple[str, bool]:
    """Read a file and remember whether it uses Windows line endings."""
    if not path.exists():
        if edit.find:
            raise EditError(f"There is no file '{edit.path}'.")
        return "", False
    if not path.is_file():
        raise EditError(f"'{edit.path}' is not a file.")
    try:
        text = path.read_bytes().decode()
    except UnicodeDecodeError:
        raise EditError(f"'{edit.path}' is not UTF-8 text.") from None
    return text.replace("\r\n", "\n"), "\r\n" in text


def _replace(text: str, edit: Edit, name: str) -> str:
    find, replace = edit.find.replace("\r\n", "\n"), edit.replace.replace("\r\n", "\n")
    if not find:
        if text:
            raise EditError(f"'{name}' already exists. Say which text to replace in it.")
        return replace
    if text.count(find) == 0 and _is_numbered(find):
        find = _without_numbers(find)
        replace = _without_numbers(replace) if _is_numbered(replace) else replace
    count = text.count(find)
    if count == 0:
        hint = "Copy it exactly, with its spaces and without line numbers."
        raise EditError(f"This text is not in '{name}': {find[:120]!r}. {hint}")
    if count > 1:
        raise EditError(
            f"This text occurs {count} times in '{name}'. Include more lines around it: {find[:120]!r}"
        )
    return text.replace(find, replace)


_NUMBER = re.compile(r"^ *\d+\| ?", re.MULTILINE)


def _is_numbered(text: str) -> bool:
    lines = text.strip("\n").split("\n")
    return all(_NUMBER.match(line) for line in lines)


def _without_numbers(text: str) -> str:
    return _NUMBER.sub("", text)


def _check_syntax(path: Path, text: str) -> None:
    """Catch a broken file early, with a clearer message than a failing test gives."""
    try:
        if path.suffix == ".py":
            compile(text, path.name, "exec", dont_inherit=True)
        elif path.suffix == ".json":
            json.loads(text)
        elif path.suffix == ".toml":
            tomllib.loads(text)
    except (SyntaxError, ValueError) as error:
        raise EditError(f"With these edits, '{path.name}' is not valid any more: {error}") from None
