"""25 real bugs from Django, each with a known culprit.

When Django's maintainers fix a regression, they often write "Regression in
<commit>" into the message. That is where the right answers come from. Each of
the 25 was also checked by running its test: it passes just before the culprit,
fails right after it, and passes again with the fix.

The agent sees the repository as it was just before the fix. Newer commits are
not reachable, so it cannot simply look the fix up.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from functools import partial
from importlib import resources
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from reposleuth.evals.harness import Bug
from reposleuth.evals.scenarios import remove_tree
from reposleuth.gitrepo import RepoError, git_env
from reposleuth.proof import TestSpec

URL = "https://github.com/django/django.git"
PYTHON = (3, 12)  # most of these Django versions need at least this one


def load() -> list[dict[str, Any]]:
    return json.loads(resources.files("reposleuth.evals").joinpath("django_bugs.json").read_text(encoding="utf-8"))


def django_bugs(
    cache: Path, only: list[str], limit: int, ask: Callable[[str], bool], with_test: bool
) -> Iterator[Bug]:
    entries = [entry for entry in load() if not only or entry["id"] in only]
    if limit:
        entries = entries[:limit]
    if with_test and sys.version_info < PYTHON:
        raise RepoError(f"Django's own tests need Python {'.'.join(map(str, PYTHON))} or newer.")
    if with_test and not all(find_spec(name) for name in ("asgiref", "sqlparse")):
        raise RepoError('Django\'s own tests need two more packages: pip install -e ".[eval]"')
    if not entries:
        return
    source = _download(cache / "django.git", ask)
    work = _working_copy(source, cache / "django")
    for entry in entries:
        test = None
        if with_test:
            command = "python tests/runtests.py --parallel=1 " + " ".join(entry["tests"])
            test = TestSpec(command, tuple(work / name for name in entry["test_files"]))
        setup = partial(_go_to, work, entry, with_test)
        yield Bug(entry["id"], entry["question"], work, entry["culprit"], test, setup=setup)


def _download(target: Path, ask: Callable[[str], bool]) -> Path:
    if (target / "HEAD").exists():
        return target
    if not shutil.which("git"):
        raise RepoError("Git was not found.")
    if not ask(f"This downloads Django's history (about 370 MB) to {target}. Start?"):
        raise RepoError("The Django suite needs Django's history.")
    target.parent.mkdir(parents=True, exist_ok=True)
    unfinished = target.with_suffix(".part")
    remove_tree(unfinished)
    done = subprocess.run(["git", "clone", "--bare", "--single-branch", URL, str(unfinished)], check=False)
    if done.returncode != 0:
        raise RepoError("The download failed. Try again.")
    unfinished.rename(target)
    return target


def _working_copy(source: Path, target: Path) -> Path:
    """A copy that shares the history but has no branches, so nothing newer can be reached by name."""
    if not (target / ".git" / "ready").exists():
        remove_tree(target)
        _git(source, "clone", "--quiet", "--shared", "--no-checkout", "--no-tags", str(source), str(target))
        head = _git(target, "rev-parse", "HEAD").strip()
        _git(target, "config", "core.longpaths", "true")
        _git(target, "remote", "remove", "origin")
        _git(target, "update-ref", "--no-deref", "HEAD", head)
        for branch in _git(target, "for-each-ref", "--format=%(refname)").split():
            _git(target, "update-ref", "-d", branch)
        (target / ".git" / "ready").touch()
    return target


def _go_to(work: Path, entry: dict[str, Any], with_test: bool) -> None:
    """Put the working copy into the state just before the fix, with the test that shows the bug."""
    _git(work, "checkout", "--quiet", "--force", "--detach", f"{entry['fixed_in']}^")
    _git(work, "clean", "--quiet", "-ffdx")
    if with_test:
        for name in entry["test_files"]:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_bytes(_git_bytes(work, "cat-file", "blob", f"{entry['fixed_in']}:{name}"))


def _git(folder: Path, *args: str) -> str:
    return _git_bytes(folder, *args).decode("utf-8", errors="replace")


def _git_bytes(folder: Path, *args: str) -> bytes:
    env = git_env() | {"GIT_ALLOW_PROTOCOL": "file"}
    done = subprocess.run(["git", *args], cwd=folder, env=env, capture_output=True, check=False)
    if done.returncode != 0:
        raise RepoError(f"git {args[0]} failed: {done.stderr.decode('utf-8', errors='replace').strip()[-300:]}")
    return done.stdout
