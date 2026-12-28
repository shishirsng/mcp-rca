"""Proof: run a test before and after a commit and compare.

A model can only suspect a commit. A test can prove it: if the test passes just
before the commit and fails right after it, that commit broke it.

Everything runs in a temporary copy, so your folder, your branch and your
uncommitted work are never touched. The copy is a clean room, not a sandbox: the
test runs with your user rights, exactly as if you had started it yourself. The
command always comes from you. A model can only choose which commit to look at.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from reposleuth import edits as editing
from reposleuth.gitrepo import SAFE_CONFIG, SHORT, GitRepo, RepoError, git_env
from reposleuth.security import is_private_path, redact

# "fails" means: with the same kind of error as on the current code. Old versions often fail for reasons
# that have nothing to do with the bug, because the test needs something that did not exist then.
Outcome = Literal["passes", "fails", "other_failure", "cannot_run"]
UNKNOWN = ("other_failure", "cannot_run")  # says nothing about whether the bug is there
Progress = Callable[[str], None]

# Names of environment variables that look like credentials. Tests do not get them.
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|^MAIL_|^OPENROUTER_", re.IGNORECASE)
_ERROR = re.compile(
    r"^(?:E +|Caused by: )?(?:[\w$]+\.)*(\w*(?:Error|Exception|Warning|Failure))\b(?: \[\w+\])?(?::|$)"
    r"|^\S+:\d+: (\w*(?:Error|Exception))$",
    re.MULTILINE,
)
_SHELL_SYNTAX = {"&&", "||", "|", ";", ">", ">>", "<", "&"}


@dataclass(frozen=True)
class TestSpec:
    """How to check for the bug. The command should fail while the bug is there."""

    __test__ = False  # tells pytest that this is not a test class

    command: str
    files: tuple[Path, ...] = ()  # test files on disk that older commits do not have
    timeout: float = 300
    good: str = ""  # a commit or tag where it still worked, if you know one
    pass_env: tuple[str, ...] = ()  # environment variables to hand over although they look secret


class TestRun(BaseModel):
    __test__ = False

    commit: str
    outcome: Outcome
    seconds: float
    output: str = ""
    errors: list[str] = []  # the kinds of errors in the whole output, such as ["TypeError"]


ProofStatus = Literal[
    "proven",
    "already_failing",
    "still_passing",
    "other_failure",
    "cannot_run",
    "flaky",
    "no_parent",
    "only_tests_changed",
]


class Proof(BaseModel):
    status: ProofStatus
    commit: str
    summary: str
    before: TestRun | None = None
    after: TestRun | None = None


class Bisection(BaseModel):
    """The result of searching the history for the first commit that fails the test."""

    commit: str = ""  # empty when the search could not settle on one commit
    summary: str
    runs: list[TestRun] = []


class FixTrial(BaseModel):
    status: Literal["works", "not_tested", "still_fails", "breaks_other_tests", "cannot_run", "invalid"]
    summary: str
    patch: str = ""
    run: TestRun | None = None


class Prover:
    """Runs one test at different commits, in a temporary copy of the repository."""

    def __init__(
        self,
        repo: GitRepo,
        test: TestSpec | None,
        suite: TestSpec | None = None,
        progress: Progress | None = None,
    ) -> None:
        self.repo, self.test, self.suite = repo, test, suite
        self.progress = progress or (lambda _message: None)
        self._results: dict[tuple[str, str], TestRun] = {}
        self._overlay: dict[str, bytes] = {}  # put into every version that is checked out
        self._if_missing: dict[str, bytes] = {}  # only put into versions that do not have the file
        for spec in filter(None, (test, suite)):
            always, if_missing = _files_for(repo, spec)
            self._overlay |= always
            self._if_missing |= if_missing
        self._folder: tempfile.TemporaryDirectory[str] | None = None
        self._lock = threading.RLock()

    @property
    def test_files(self) -> list[str]:
        """The files that belong to the test. A fix must not change them."""
        return [*self._overlay, *self._if_missing]

    # ------------------------------------------------------------------ the temporary copy

    @property
    def copy(self) -> Path:
        if self._folder is None:
            self._folder = tempfile.TemporaryDirectory(prefix="reposleuth-", ignore_cleanup_errors=True)
            target = Path(self._folder.name).resolve() / "copy"
            # --shared borrows the original's objects, so even a big repository is copied in a moment.
            source = str(self.repo.root)
            options = ("--quiet", "--shared", "--no-checkout", "--template=")
            self._git("clone", *options, source, str(target), cwd=self.repo.root)
        return Path(self._folder.name).resolve() / "copy"

    def close(self) -> None:
        if self._folder:
            self._folder.cleanup()
            self._folder = None

    def __enter__(self) -> Prover:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        env = git_env() | {"GIT_ALLOW_PROTOCOL": "file"}
        safe = (*SAFE_CONFIG, "-c", "advice.detachedHead=false")
        done = subprocess.run(
            ["git", *safe, *args], cwd=cwd or self.copy, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", errors="replace", timeout=600, check=False,
        )  # fmt: skip
        if done.returncode != 0:
            raise RepoError(f"Could not prepare the temporary copy: {redact(done.stderr.strip()[-400:])}")
        return done.stdout

    def _check_out(self, sha: str) -> None:
        self._git("reset", "--quiet", "--hard") if (self.copy / ".git" / "index").exists() else None
        self._git("checkout", "--quiet", "--force", "--detach", sha)
        # Also removes __pycache__. Python would otherwise reuse a compiled file when two versions of a
        # source file have the same size and time stamp, and the test would run the wrong code.
        self._git("clean", "--quiet", "-ffdx")
        for name, data in {**self._if_missing, **self._overlay}.items():
            target = self.copy / name
            if name in self._overlay or not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

    # ------------------------------------------------------------------ running the test

    def _execute(self, spec: TestSpec, sha: str) -> TestRun:
        """Run a command in the copy, as it is right now."""
        args = split_command(spec.command)
        started = time.monotonic()
        try:
            code, output = _run_and_wait(args, self.copy, test_env(self.copy, spec.pass_env), spec.timeout)
        except OSError as error:
            return TestRun(commit=sha, outcome="cannot_run", seconds=0, output=f"Could not start it: {error}")
        seconds = round(time.monotonic() - started, 2)
        text = redact(output.replace(str(self.copy), "<copy>"))
        if code is None:
            text += f"\nStopped after {spec.timeout:g} seconds."
        errors = sorted({first or second for first, second in _ERROR.findall(text)})
        return TestRun(
            commit=sha, outcome=_outcome(args, code), seconds=seconds, output=_tail(text), errors=errors
        )

    def run_at(self, sha: str, again: bool = False) -> TestRun:
        """The test's result at a commit. Results are remembered unless ``again`` is set."""
        if self.test is None:
            raise RepoError("There is no test command, so nothing can be proven.")
        with self._lock:
            key = (sha, self.test.command)
            if again or key not in self._results:
                self._check_out(sha)
                run = self._execute(self.test, sha)
                if run.outcome == "fails" and self._fails_differently(sha, run):
                    run.outcome = "other_failure"
                self.progress(f"test at {sha[:SHORT]}: {run.outcome.replace('_', ' ')} ({run.seconds:.1f} s)")
                if again:
                    return run
                self._results[key] = run
            return self._results[key]

    def _fails_differently(self, sha: str, run: TestRun) -> bool:
        """True if the test fails here with none of the errors that it gives on the current code."""
        head = self.repo.resolve("HEAD")
        if sha == head:
            return False
        today = self.run_at(head)
        return (
            today.outcome == "fails" and bool(today.errors and run.errors) and not {*today.errors} & {*run.errors}
        )

    # ------------------------------------------------------------------ the questions it can answer

    def reproduce(self) -> TestRun:
        """Does the test fail on the current code? If it does not, there is nothing to investigate."""
        return self.run_at(self.repo.resolve("HEAD"))

    def prove(self, commit: str) -> Proof:
        """Compare the test's result just before a commit with its result right after it."""
        sha = self.repo.resolve(commit)
        parent = self.repo.parent(sha)
        if parent is None:
            return Proof(
                status="no_parent", commit=sha, summary="This is the first commit, so there is no 'before'."
            )
        before, after = self.run_at(parent), self.run_at(sha)

        def result(status: ProofStatus, summary: str) -> Proof:
            return Proof(status=status, commit=sha, summary=summary, before=before, after=after)

        if before.outcome == "passes" and after.outcome == "other_failure":
            today = " or ".join(self.reproduce().errors)
            text = f"The test fails at this commit, but with {' or '.join(after.errors)}. Today it is {today}."
            return result("other_failure", f"{text} That looks like another problem.")
        for run, where in ((before, "Just before this commit"), (after, "At this commit")):
            if run.outcome in UNKNOWN:
                why = f"fails for another reason ({', '.join(run.errors)})" if run.errors else "cannot run"
                return result("cannot_run", f"{where} the test {why}, so the versions cannot be compared.")
        if before.outcome == "fails":
            return result("already_failing", "The test already failed before this commit, so the cause is older.")
        if after.outcome == "passes":
            return result("still_passing", "The test still passes at this commit, so something later broke it.")
        changed = self.repo.files_changed(sha)
        if changed and all(_is_test(name) or name in self.test_files for name in changed):
            text = (
                "This commit changes nothing but tests, so it did not break the code. The test itself was "
                "different before. Use --with-file to check every version with the same test file."
            )
            return result("only_tests_changed", text)
        # Once more, in case the test fails only now and then.
        if self.run_at(parent, again=True).outcome != "passes" or self.run_at(sha, again=True).outcome != "fails":
            text = "The test does not give the same result every time, so it cannot prove anything."
            return result("flaky", text)
        return result("proven", "The test passes just before this commit and fails right after it.")

    def find_first_bad(self, good: str = "", max_runs: int = 40) -> Bisection:
        """Search the history for the first commit that fails the test, halving the range each time."""
        runs: list[TestRun] = []

        def check(sha: str) -> Outcome:
            runs.append(self.run_at(sha))
            return runs[-1].outcome

        bad = self.repo.resolve("HEAD")
        if check(bad) != "fails":
            return Bisection(summary="The test does not fail on the current code.", runs=runs)
        good = good or (self.test.good if self.test else "")
        if good:
            start = self.repo.resolve(good)
            if check(start) != "passes":
                return Bisection(summary=f"The test does not pass at {start[:SHORT]} either.", runs=runs)
        else:
            bad, start, problem = self._find_good(bad, check)
            if not start:
                return Bisection(summary=problem, runs=runs)

        goods, skipped = [start], set()
        while len(runs) < max_runs:
            # Best split first. The list holds every commit that could still be the cause, "bad" included.
            listing = self.repo.git("rev-list", "--bisect-all", bad, *(f"^{g}" for g in goods))
            open_ones = [line.split()[0] for line in listing.splitlines()]
            left = [c for c in open_ones if c != bad and c not in skipped]
            if not left:
                if any(c in skipped for c in open_ones):
                    text = f"The cause is {bad[:SHORT]} or a commit just before it, where the test cannot tell."
                    return Bisection(summary=text, runs=runs)
                text = f"{self.repo.commit(bad)} is the first commit that fails the test."
                return Bisection(commit=bad, summary=text, runs=runs)
            outcome = check(left[0])
            if outcome == "fails":
                bad = left[0]
            elif outcome == "passes":
                goods.append(left[0])
            else:
                skipped.add(left[0])
        return Bisection(summary=f"Stopped after {max_runs} test runs.", runs=runs)

    def _find_good(self, head: str, check: Callable[[str], Outcome]) -> tuple[str, str, str]:
        """Look for a commit where the test passes. Returns (a failing commit, a passing one, problem)."""
        line = self.repo.git("rev-list", "--first-parent", "--max-count=20000", head).split()
        seen: dict[int, Outcome] = {0: "fails"}

        def look(position: int) -> bool:
            seen[position] = check(line[position])
            return seen[position] == "passes"

        def result(position: int) -> tuple[str, str, str]:
            newest_failure = max(p for p, outcome in seen.items() if p < position and outcome == "fails")
            return line[newest_failure], line[position], ""

        # First go back 1, 2, 4, 8 ... commits. Give up after three versions in a row that say nothing.
        step, silent = 1, 0
        while step // 2 < len(line) - 1 and silent < 3:
            position = min(step, len(line) - 1)
            if look(position):
                return result(position)
            silent = silent + 1 if seen[position] in UNKNOWN else 0
            step *= 2

        # Then look into the gaps that were jumped over. The best place is where "fails" turns into "says
        # nothing", because the versions in which the test passes must lie in between.
        for _ in range(20):
            gaps = [(newer, older) for newer, older in pairwise(sorted(seen)) if older - newer > 1]
            edges = [(a, b) for a, b in gaps if seen[a] == "fails" and seen[b] in UNKNOWN]
            if not gaps:
                break
            newer, older = max(edges or gaps, key=lambda gap: (gap[1] - gap[0]) / (gap[0] + 1))
            if look((newer + older) // 2):
                return result((newer + older) // 2)

        oldest = max(position for position, outcome in seen.items() if outcome == "fails")
        text = (
            "No older version was found in which the test passes. It fails like this back to "
            f"{line[oldest][:SHORT]}. If you know a version that worked, name it with --good."
        )
        return "", "", text

    def try_fix(self, changes: Sequence[editing.Edit]) -> FixTrial:
        """Apply a proposed fix to the copy of the current commit and run the test on it."""
        head = self.repo.resolve("HEAD")
        with self._lock:
            suite_before = self._suite_at_head(head)
            self._check_out(head)
            copy = GitRepo(self.copy)
            try:
                files = editing.prepare(copy, changes, keep=set(self.test_files))
            except editing.EditError as error:
                return FixTrial(status="invalid", summary=str(error))
            editing.write(files)
            names = [path.relative_to(copy.root).as_posix() for path in files]
            self._git("add", "--intent-to-add", "--", *names)
            patch = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color", "HEAD", "--", *names)
            if not patch.strip():
                return FixTrial(status="invalid", summary="The edits change nothing.")
            if self.test is None:
                text = "It applies cleanly, but there is no test to check it with."
                return FixTrial(status="not_tested", summary=text, patch=patch)

            run = self._execute(self.test, "fix")
            self.progress(f"test with the fix: {run.outcome.replace('_', ' ')} ({run.seconds:.1f} s)")
            if run.outcome == "cannot_run":
                text = "The test could not run with the fix."
                return FixTrial(status="cannot_run", summary=text, patch=patch, run=run)
            if run.outcome == "fails":
                text = "The test still fails with the fix."
                return FixTrial(status="still_fails", summary=text, patch=patch, run=run)
            text = "The failing test passes with the fix."
            if self.suite and suite_before:
                after = self._execute(self.suite, "fix")
                self.progress(f"whole test suite with the fix: {after.outcome.replace('_', ' ')}")
                if after.outcome != "passes" and suite_before.outcome == "passes":
                    text = "The test passes, but other tests that worked before now fail."
                    return FixTrial(status="breaks_other_tests", summary=text, patch=patch, run=after)
                if after.outcome == "passes":
                    text = "The failing test passes with the fix, and so does the whole test suite."
            return FixTrial(status="works", summary=text, patch=patch, run=run)

    def _suite_at_head(self, head: str) -> TestRun | None:
        if self.suite is None:
            return None
        key = (head, self.suite.command)
        if key not in self._results:
            self._check_out(head)
            self._results[key] = self._execute(self.suite, head)
        return self._results[key]


# ---------------------------------------------------------------------- helpers


def split_command(command: str) -> list[str]:
    """Split a command into words. No shell is involved, so shell syntax is refused."""
    if os.name == "nt":
        words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else w
                 for w in shlex.split(command, posix=False)]  # fmt: skip
    else:
        words = shlex.split(command)
    if not words:
        raise RepoError("The test command is empty.")
    if _SHELL_SYNTAX & set(words):
        raise RepoError("The test command must be one program. Put several steps in a script and run that.")
    if words[0] in ("python", "python3"):
        # The Python that runs RepoSleuth, so that a virtual environment is respected on Windows too.
        return [sys.executable, *words[1:]]
    if words[0] == "pytest":
        return [sys.executable, "-m", "pytest", *words[1:]]
    return [shutil.which(words[0]) or words[0], *words[1:]]


def test_env(copy: Path, pass_env: Sequence[str] = ()) -> dict[str, str]:
    """Your environment, minus Git's own variables and anything that looks like a credential."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name in pass_env or not (name.startswith("GIT_") or _SECRET_NAME.search(name))
    }
    # If the project is installed in editable mode, "import project" would load the original folder.
    # Putting the copy first makes sure that the copied version is the one being tested.
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in (copy, copy / "src"))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


test_env.__test__ = False  # type: ignore[attr-defined]


def _files_for(repo: GitRepo, spec: TestSpec) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """The files that make up the test, so that old and new code are checked with the same test.

    Returns two groups. The first is put into every version: files you passed with ``--with-file``, test
    files that the command names, and anything it names that is not committed yet. The second is the script
    that the command starts, such as ``tests/runtests.py``. Each version should use its own, because
    today's script may need things that did not exist then. Today's is used only where there is none.
    """
    always: dict[str, bytes] = {}
    if_missing: dict[str, bytes] = {}
    for path in spec.files:
        full = path.expanduser().resolve()
        if not full.is_file():
            raise RepoError(f"There is no test file at {path}.")
        inside = full.is_relative_to(repo.root)
        always[full.relative_to(repo.root).as_posix() if inside else full.name] = full.read_bytes()

    words = split_command(spec.command)
    script = _script(words)
    for word in words if script == words[0] else words[1:]:
        file = _named_file(repo.root, word)
        if file is None:
            continue
        name = file.relative_to(repo.root).as_posix()
        if name in always or is_private_path(name):
            continue
        own_version = word == script and _is_committed(repo, name)
        (if_missing if own_version else always)[name] = file.read_bytes()
    return always, if_missing


def _script(words: list[str]) -> str:
    """The script that a command starts: 'x.py' in 'python x.py a b', or the program itself."""
    if words[0] != sys.executable:
        return words[0]
    first = next((word for word in words[1:] if not word.startswith("-")), "")
    return "" if {"-m", "-c"} & set(words[1 : words.index(first)] if first else words) else first


def _named_file(root: Path, word: str) -> Path | None:
    """Find the file behind 'tests/test_a.py::test_x' or behind 'tests.test_a.ClassName.test_x'."""
    names = [word.split("::")[0].replace("\\", "/")]
    if re.fullmatch(r"\w+(\.\w+)+", word):
        parts = word.split(".")
        names += ["/".join(parts[:n]) + ".py" for n in range(len(parts), 0, -1)]
    for name in names:
        full = (root / name).resolve()
        if name and full.is_file() and full.is_relative_to(root):
            return full
    return None


def _is_committed(repo: GitRepo, name: str) -> bool:
    """True if Git has exactly this version of the file."""
    return bool(repo.git("ls-files", "--", name)) and not repo.git("diff", "--name-only", "HEAD", "--", name)


def _is_test(name: str) -> bool:
    """True for files that are tests by their name or folder, in the usual languages."""
    parts = name.lower().split("/")
    file = parts[-1]
    in_folder = any(part in ("test", "tests", "__tests__", "spec", "testing") for part in parts[:-1])
    return in_folder or bool(re.search(r"(^|[._-])(test|tests|spec)([._-]|$)", file))


def _outcome(args: list[str], code: int | None) -> Outcome:
    if code == 0:
        return "passes"
    if code is None or code == 125:  # 125 means "skip this commit", as in git bisect
        return "cannot_run"
    if "pytest" in args and code in (3, 4, 5):  # internal error, wrong usage, no tests found
        return "cannot_run"
    return "fails"


def _run_and_wait(args: list[str], cwd: Path, env: dict[str, str], timeout: float) -> tuple[int | None, str]:
    """Run a program and stop it, with everything it started, when it takes too long."""
    options = {"creationflags": 0x200} if os.name == "nt" else {"start_new_session": True}
    process = subprocess.Popen(
        args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", **options,
    )  # fmt: skip
    try:
        output, _ = process.communicate(timeout=timeout)
        return process.returncode, output
    except subprocess.TimeoutExpired:
        _stop(process)
        try:
            output, _ = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            output = ""
        return None, output


def _stop(process: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        os.killpg(process.pid, signal.SIGKILL)


def _tail(text: str, lines: int = 25, chars: int = 2500) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:])[-chars:]
