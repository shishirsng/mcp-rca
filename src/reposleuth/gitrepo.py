"""Read-only access to a Git repository.

Every question RepoSleuth asks a repository goes through this file. It cannot
change the repository: only the commands in ``READ_ONLY_COMMANDS`` can run, and
values that come from a model are never placed where Git could read them as an
option.
"""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from reposleuth.security import is_private_path, private_pathspecs, redact

READ_ONLY_COMMANDS = frozenset(
    {"blame", "cat-file", "check-ignore", "diff", "grep", "log", "ls-files", "merge-base", "rev-list",
     "rev-parse", "show"}
)  # fmt: skip

# A repository's own config can name programs for Git to start. Switch those off.
SAFE_CONFIG = (
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "log.showSignature=false",
    "-c", "core.quotePath=false",
    "-c", "color.ui=false",
)  # fmt: skip
SAFE_DIFF = ("--no-ext-diff", "--no-textconv", "--no-color", "-M", "--src-prefix=a/", "--dst-prefix=b/")

MAX_READ_LINES = 300
MAX_DIFF_LINES = 400
MAX_BLAME_LINES = 120
MAX_MATCHES = 50
MAX_CHARS = 14_000
MAX_LINE = 300
MAX_FILE_BYTES = 5_000_000
SHORT = 12


class RepoError(Exception):
    """A problem the caller can fix, such as a wrong path or an unknown commit."""


@dataclass(frozen=True)
class Commit:
    sha: str
    date: str
    author: str
    subject: str

    def __str__(self) -> str:
        return f"{self.sha[:SHORT]}  {self.date}  {self.author}  {self.subject}"


def git_env() -> dict[str, str]:
    """The environment for Git: never prompts, never opens a pager, never uses the network."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_EXEC_PATH"}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_PAGER="cat",
        GIT_ALLOW_PROTOCOL="none",
        GIT_LFS_SKIP_SMUDGE="1",
        LC_ALL="C.UTF-8",
        LANGUAGE="C",
    )
    return env


class GitRepo:
    """One repository, opened for reading."""

    def __init__(self, path: str | Path, timeout: float = 30.0) -> None:
        self.timeout = timeout
        folder = Path(path).expanduser()
        if not folder.is_dir():
            raise RepoError(f"There is no folder at {folder}.")
        self.root = folder.resolve()
        self.root = Path(self.git("rev-parse", "--show-toplevel").strip()).resolve()
        if self._run("rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
            raise RepoError(f"{self.root} has no commits yet.")

    @property
    def name(self) -> str:
        return self.root.name

    # ------------------------------------------------------------------ running Git

    def _run(self, command: str, *args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        if command not in READ_ONLY_COMMANDS:
            raise RepoError(f"'git {command}' is not allowed. RepoSleuth only reads repositories.")
        limit = timeout or self.timeout
        try:
            return subprocess.run(
                ["git", *SAFE_CONFIG, command, *args],
                cwd=self.root,
                env=git_env(),
                stdin=subprocess.DEVNULL,  # an MCP server's own stdin carries its messages
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=limit,
                check=False,
            )
        except FileNotFoundError:
            raise RepoError("Git was not found. Install Git and make sure it is on your PATH.") from None
        except subprocess.TimeoutExpired:
            raise RepoError(
                f"'git {command}' took longer than {limit:g} seconds. Narrow it down with a path."
            ) from None

    def git(self, command: str, *args: str, timeout: float | None = None) -> str:
        """Run a read-only Git command and return its output."""
        done = self._run(command, *args, timeout=timeout)
        if done.returncode != 0:
            raise RepoError(_explain(done.stderr, self.root))
        return done.stdout

    # ------------------------------------------------------------------ paths and commits

    def _git_path(self, path: str) -> str:
        """Check a path that will be looked up inside Git, and return it relative to the root."""
        raw = path.strip().replace("\\", "/")
        if not raw or "\0" in raw:
            raise RepoError("The path is empty.")
        if Path(raw).is_absolute():
            try:
                raw = Path(raw).resolve().relative_to(self.root).as_posix()
            except ValueError:
                raise RepoError(f"'{path}' is outside the repository.") from None
        clean = posixpath.normpath(raw)
        if clean == ".." or clean.startswith(("../", "/")):
            raise RepoError(f"'{path}' is outside the repository.")
        if is_private_path(clean):
            raise RepoError(f"'{path}' is private (.git, .env and key files are never shown).")
        return clean

    def locate(self, path: str) -> tuple[str, Path]:
        """Check a path that will be opened on disk. Links are followed before the check."""
        clean = self._git_path(path)
        if os.name == "nt" and ":" in clean:
            raise RepoError(f"'{path}' is not a normal file name.")
        full = (self.root / clean).resolve()
        if not full.is_relative_to(self.root):
            raise RepoError(f"'{path}' is outside the repository.")
        if is_private_path(full.relative_to(self.root).as_posix()):
            raise RepoError(f"'{path}' is private (.git, .env and key files are never shown).")
        return clean, full

    def resolve(self, ref: str) -> str:
        """Turn 'HEAD~2', a branch, a tag or a short hash into a full commit hash."""
        ref = ref.strip()
        if not ref or ref.startswith("-") or any(c.isspace() or not c.isprintable() for c in ref):
            raise RepoError(f"'{ref}' is not a commit. Use a hash from git_log.")
        done = self._run("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        sha = done.stdout.strip()
        if done.returncode != 0 or not sha:
            raise RepoError(f"There is no commit '{ref}' in this repository. Use a hash from git_log.")
        return sha

    def commit(self, ref: str) -> Commit:
        line = self.git("show", "-s", "--date=short", "--format=%H%x09%ad%x09%an%x09%s", self.resolve(ref))
        return _parse_commit(line.splitlines()[0])

    def parent(self, sha: str) -> str | None:
        """The first parent, or None for the very first commit."""
        done = self._run("rev-parse", "--verify", "--quiet", f"{sha}^1")
        return done.stdout.strip() or None

    def is_in_history(self, sha: str) -> bool:
        """True if the commit is part of the branch that is checked out now."""
        return self._run("merge-base", "--is-ancestor", sha, "HEAD").returncode == 0

    def files_changed(self, sha: str) -> list[str]:
        out = self._commit_diff(sha, "--name-only", "-z")
        return [name for name in out.split("\0") if name and not is_private_path(name)]

    def _commit_diff(self, sha: str, *options: str, path: str = "") -> str:
        """What a commit changed. A merge is compared with its first parent."""
        where = ["--", path] if path else ["--", ".", *private_pathspecs()]
        parent = self.parent(sha)
        if parent:
            return self.git("diff", *SAFE_DIFF, *options, parent, sha, *where)
        return self.git("show", "--format=", *SAFE_DIFF, *options, sha, *where)

    # ------------------------------------------------------------------ plain text, for evidence checks

    def diff_text(self, sha: str) -> str:
        return redact(self._commit_diff(sha))

    def file_text(self, path: str, ref: str = "") -> str:
        """A whole file as text, from the working folder or, with ``ref``, from a commit."""
        if ref:
            clean, sha = self._git_path(path), self.resolve(ref)
            done = self._run("cat-file", "blob", f"{sha}:{clean}")
            if done.returncode != 0:
                raise RepoError(f"'{path}' does not exist in {sha[:SHORT]}.{self._did_you_mean(clean)}")
            text = done.stdout
            if "\0" in text[:8192]:
                raise RepoError(f"'{path}' is not a text file.")
            return redact(text.replace("\r\n", "\n"))

        clean, full = self.locate(path)
        if not full.exists():
            raise RepoError(f"There is no file '{path}'.{self._did_you_mean(clean)}")
        if not full.is_file():
            raise RepoError(f"'{path}' is a folder. Use list_files to see inside it.")
        if self._run("check-ignore", "--quiet", "--", clean).returncode == 0:
            raise RepoError(f"'{path}' is ignored by Git, so it is not shown.")
        if full.stat().st_size > MAX_FILE_BYTES:
            raise RepoError(f"'{path}' is too large to read ({full.stat().st_size:,} bytes).")
        data = full.read_bytes()
        if b"\0" in data[:8192]:
            raise RepoError(f"'{path}' is not a text file.")
        return redact(data.decode("utf-8", errors="replace").replace("\r\n", "\n"))

    def _did_you_mean(self, clean: str) -> str:
        name = posixpath.basename(clean).lower()
        same = [f for f in self._tracked_files() if posixpath.basename(f).lower() == name]
        return f" Did you mean {', '.join(same[:3])}?" if same else " Use list_files to see what exists."

    def _tracked_files(self, *pathspec: str) -> list[str]:
        out = self.git("ls-files", "-z", "--", *pathspec)
        return [f for f in out.split("\0") if f and not is_private_path(f)]

    # ------------------------------------------------------------------ the answers the tools give

    def overview(self) -> str:
        """A one-screen introduction to the repository."""
        head = self.commit("HEAD")
        branch = self.git("rev-parse", "--abbrev-ref", "HEAD").strip()
        count = int(self.git("rev-list", "--count", "HEAD"))
        first = self.git("log", "--max-parents=0", "--date=short", "--format=%ad", "HEAD").split()
        files = self._tracked_files()
        kinds = Counter(posixpath.splitext(f)[1] or "no extension" for f in files)
        main_kinds = ", ".join(f"{kind} ({n})" for kind, n in kinds.most_common(5))
        tops = Counter(f.split("/", 1)[0] + "/" if "/" in f else f for f in files)
        shown = [f"{name} ({n} files)" if name.endswith("/") else name for name, n in tops.most_common(25)]
        dirty = [f for f in self.git("diff", "--name-only", "-z", "HEAD").split("\0") if f]
        dirty = [f for f in dirty if not is_private_path(f)]
        lines = [
            f"Repository: {self.name}",
            f"Branch: {'(detached)' if branch == 'HEAD' else branch}",
            f"Latest commit: {head}",
            f"History: {count:,} commits since {min(first) if first else 'unknown'}",
            f"Files: {len(files):,} tracked, mostly {main_kinds}",
            f"Top level: {', '.join(shown)}",
        ]
        if dirty:
            lines.append(f"Uncommitted changes in: {', '.join(dirty[:10])}{' ...' if len(dirty) > 10 else ''}")
        lines += ["", "Newest commits:", *(str(c) for c in self._log("--max-count=15"))]
        return redact("\n".join(lines))

    def list_files(self, path: str = "", glob: str = "") -> str:
        """Files under a folder and/or matching a pattern. A big answer becomes a list of folders."""
        folder = self._git_path(path) if path and path.strip(" ./\\") else ""
        files = self._tracked_files(*([folder] if folder else []))
        if glob:
            wanted = set(self._tracked_files(_glob(glob)))
            files = [f for f in files if f in wanted]
        if not files:
            raise RepoError("No tracked files match. Try list_files with no arguments.")
        if len(files) <= 200:
            return "\n".join(files)
        depth = folder.count("/") + 2 if folder else 1
        folders = Counter("/".join(f.split("/")[:depth]) + ("/" if f.count("/") >= depth else "") for f in files)
        listing = [f"{name}  ({n} files)" if name.endswith("/") else name for name, n in sorted(folders.items())]
        shown = "\n".join(listing[:200])
        more = f"\n... and {len(listing) - 200} more entries" if len(listing) > 200 else ""
        return f"{len(files):,} files. Showing one level; pass path or glob to go deeper.\n{shown}{more}"

    def search(self, pattern: str, glob: str = "", literal: bool = False, ignore_case: bool = False) -> str:
        """Lines that match a regular expression, or a plain text when ``literal`` is set."""
        if not pattern.strip():
            raise RepoError("The search pattern is empty.")
        where = ["--", *([_glob(glob)] if glob else ["."]), *private_pathspecs()]
        flags = ["-n", "-I", "-z", "--full-name", "--untracked", *(["-i"] if ignore_case else [])]
        # "-e" marks the next value as the pattern. Without it, a pattern that starts with "-" would be
        # read as an option, and some of Git's options start other programs.
        done = self._run("grep", *flags, "-F" if literal else "-P", "-e", pattern, *where)
        if done.returncode > 1 and not literal and "perl" in done.stderr.lower() and "compiled" in done.stderr:
            done = self._run("grep", *flags, "-E", "-e", pattern, *where)
        if done.returncode > 1:
            raise RepoError(f"{_explain(done.stderr, self.root)}. To search for plain text, set literal=true.")

        matches = []
        for row in done.stdout.split("\n"):
            name, _, rest = row.partition("\0")
            found = re.match(r"(\d+)[\0:](.*)", rest)
            if found and not is_private_path(name):
                matches.append(f"{name}:{found[1]}: {_short(found[2].strip())}")
        if not matches:
            hint = "" if ignore_case else " Try ignore_case=true or a shorter pattern."
            return f"No matches.{hint} If the code may have been deleted, try search_history."
        shown = redact("\n".join(matches[:MAX_MATCHES]))
        if len(matches) > MAX_MATCHES:
            extra = len(matches) - MAX_MATCHES
            shown += f"\n... {extra:,} more matches. Narrow it down with glob or a longer pattern."
        return shown

    def read_file(self, path: str, start_line: int = 1, end_line: int = 0, ref: str = "") -> str:
        """Part of a file, with line numbers."""
        text = self.file_text(path, ref)
        lines = text.split("\n")
        if lines and not lines[-1]:
            lines.pop()
        where = f"{self._git_path(path)}{f' at {self.resolve(ref)[:SHORT]}' if ref else ''}"
        if not lines:
            return f"{where} is empty."
        start = max(1, start_line)
        if start > len(lines):
            raise RepoError(f"'{path}' has only {len(lines)} lines.")
        last = min(end_line if end_line >= start else len(lines), len(lines), start + MAX_READ_LINES - 1)
        body, last = _numbered(lines, start, last)
        more = f"  Next: start_line={last + 1}" if last < len(lines) else ""
        return f"{where}, lines {start}-{last} of {len(lines)}.{more}\n{body}"

    def _log(self, *options: str) -> list[Commit]:
        out = self.git("log", "--date=short", "--format=%H%x09%ad%x09%an%x09%s", *options)
        return [_parse_commit(line) for line in out.splitlines() if line]

    def log(self, path: str = "", max_count: int = 20, skip: int = 0, since: str = "") -> str:
        """Commits, newest first. Follows a file through renames."""
        count = min(max(1, max_count), 100)
        options = ["--no-merges", f"--max-count={count}", f"--skip={max(0, skip)}"]
        if since:
            options.append(f"--since={since}")
        if path and path.strip(" ./\\"):
            clean = self._git_path(path)
            is_folder = (self.root / clean).is_dir()
            options += [*([] if is_folder else ["--follow"]), "HEAD", "--", clean]
        else:
            options.append("HEAD")
        commits = self._log(*options)
        if not commits:
            return "No commits match."
        more = f"\n... there may be more: skip={max(0, skip) + count}" if len(commits) == count else ""
        return redact("\n".join(map(str, commits)) + more)

    def show(self, commit: str, path: str = "", start_line: int = 1) -> str:
        """A commit's message and what it changed."""
        sha = self.resolve(commit)
        clean = self._git_path(path) if path else ""
        header = self.git("show", "-s", "--date=short", "--format=commit %H%nauthor %an, %ad%n%n%B", sha).strip()
        if len(self.git("rev-list", "--parents", "--max-count=1", sha).split()) > 2:
            header += "\n\n(This is a merge. The changes below are compared with its first parent.)"
        stat = self._commit_diff(sha, "--stat=100", path=clean).strip("\n")
        patch = self._commit_diff(sha, path=clean)
        if not patch.strip():
            touched = ", ".join(self.files_changed(sha)[:10]) or "no text files"
            return redact(f"{header}\n\nNothing to show{f' for {clean}' if clean else ''}. It changed: {touched}")
        body = _page(patch, start_line, MAX_DIFF_LINES, "Pass path to see one file, or")
        return redact(f"{header}\n\n{stat}\n\n{body}")

    def diff(self, base: str, head: str = "HEAD", path: str = "", start_line: int = 1) -> str:
        """What changed between two points in history, such as two releases."""
        old, new = self.resolve(base), self.resolve(head)
        clean = self._git_path(path) if path else ""
        where = ["--", clean] if clean else ["--", ".", *private_pathspecs()]
        commits = self._log("--no-merges", "--max-count=40", f"{old}..{new}", "--", *([clean] if clean else ["."]))
        patch = self.git("diff", *SAFE_DIFF, old, new, *where)
        if not patch.strip():
            return f"No differences between {old[:SHORT]} and {new[:SHORT]}."
        listed = "\n".join(map(str, commits)) or "none"
        body = _page(patch, start_line, MAX_DIFF_LINES, "Pass path to see one file, or")
        return redact(f"Commits in between (newest first, up to 40):\n{listed}\n\n{body}")

    def blame(self, path: str, start_line: int = 1, end_line: int = 0, ref: str = "HEAD") -> str:
        """Which commit last changed each line. Changes to spacing are ignored."""
        clean, sha = self._git_path(path), self.resolve(ref or "HEAD")
        total = self.file_text(path, sha).rstrip("\n").count("\n") + 1
        start = max(1, start_line)
        if start > total:
            raise RepoError(f"'{path}' has only {total} lines in {sha[:SHORT]}.")
        end = min(end_line if end_line >= start else total, total, start + MAX_BLAME_LINES - 1)
        out = self.git("blame", "-w", "--porcelain", "--no-textconv", f"-L{start},{end}", sha, "--", clean)

        about: dict[str, dict[str, str]] = {}
        rows, current, number = [], "", 0
        for line in out.split("\n"):
            if line.startswith("\t"):
                rows.append((current, number, line[1:]))
            elif len(words := line.split(" ")) >= 3 and len(words[0]) in (40, 64) and words[2].isdigit():
                current, number = words[0], int(words[2])
                about.setdefault(current, {})
            elif current:
                key, _, value = line.partition(" ")
                about[current].setdefault(key, value)

        commits = [
            Commit(
                c,
                _day(about[c].get("author-time", "0")),
                about[c].get("author", ""),
                about[c].get("summary", ""),
            )
            for c in dict.fromkeys(row[0] for row in rows)
        ]
        more = f"  Next: start_line={end + 1}" if end < total else ""
        report = [f"{clean} as of {sha[:SHORT]}, lines {start}-{end} of {total}.{more}"]
        report += [f"{c[:SHORT]} {n:>5}| {_short(text)}" for c, n, text in rows]
        report += ["", "Commits:", *map(str, commits)]
        return redact("\n".join(report))

    def search_history(self, text: str, path: str = "", regex: bool = False, max_count: int = 10) -> str:
        """Commits that added or removed a piece of text. Finds code that no longer exists."""
        if not text.strip():
            raise RepoError("The search text is empty.")
        where = ["--", self._git_path(path)] if path else ["--", ".", *private_pathspecs()]
        options = ["--no-merges", "--no-ext-diff", "--no-textconv", "--date=short", "--name-only"]
        options += [f"--max-count={min(max(1, max_count), 30)}", "--format=%x01%H%x09%ad%x09%an%x09%s"]
        # The text is glued to the option, so Git cannot read it as another option.
        change = f"-G{text}" if regex else f"-S{text}"
        out = self.git("log", change, *options, "HEAD", *where, timeout=max(self.timeout, 90))
        found = []
        for block in out.split("\x01")[1:]:
            first, *names = [line for line in block.splitlines() if line]
            files = ", ".join(n for n in names if not is_private_path(n))
            found.append(f"{_parse_commit(first)}\n    in {files}")
        if not found:
            return "No commit added or removed that text. Check the spelling, or try regex=true."
        return redact("Commits that added or removed it, newest first:\n" + "\n".join(found))


# ---------------------------------------------------------------------- small helpers


def _parse_commit(line: str) -> Commit:
    sha, date, author, subject = (*line.split("\t", 3), "", "", "")[:4]
    return Commit(sha, date, author, subject)


def _glob(pattern: str) -> str:
    """'*.py' should match in every folder, and 'app/**/*.py' should match app/x.py too."""
    pattern = pattern.strip().replace("\\", "/")
    if pattern.startswith(("/", ":", "-")) or ".." in pattern.split("/"):
        raise RepoError(f"'{pattern}' is not a file pattern. Example: *.py")
    return f":(glob){pattern}" if "**" in pattern else pattern


def _short(line: str) -> str:
    return line if len(line) <= MAX_LINE else line[:MAX_LINE] + " ... (line cut)"


def _numbered(lines: list[str], start: int, end: int) -> tuple[str, int]:
    """Number lines start..end, stopping early when the answer gets too long."""
    rows: list[str] = []
    size, last = 0, start - 1
    for n in range(start, end + 1):
        row = f"{n:>5}| {_short(lines[n - 1])}"
        size += len(row) + 1
        if rows and size > MAX_CHARS:
            break
        rows.append(row)
        last = n
    return "\n".join(rows), last


def _page(text: str, start: int, limit: int, hint: str) -> str:
    """One page of a diff. Diffs have no line numbers of their own, so none are added."""
    lines = text.rstrip("\n").split("\n")
    start = max(1, start)
    if start > len(lines):
        raise RepoError(f"The diff has only {len(lines)} lines.")
    rows: list[str] = []
    size = 0
    for line in lines[start - 1 : start - 1 + limit]:
        row = _short(line)
        size += len(row) + 1
        if rows and size > MAX_CHARS:
            break
        rows.append(row)
    last = start - 1 + len(rows)
    if last < len(lines):
        rows.append(f"... diff lines {start}-{last} of {len(lines)}. {hint} start_line={last + 1} for more.")
    return "\n".join(rows)


def _day(timestamp: str) -> str:
    try:
        return datetime.fromtimestamp(int(timestamp), UTC).strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        return "unknown"


def _explain(stderr: str, root: Path) -> str:
    """Turn Git's error text into one helpful sentence."""
    text = redact(stderr.strip())
    if "not a git repository" in text:
        return f"{root} is not a Git repository."
    if "dubious ownership" in text:
        return (
            f"Git refuses to open {root} because another user owns the folder. If you trust it, run: "
            f'git config --global --add safe.directory "{root.as_posix()}"'
        )
    first = next((line for line in text.splitlines() if line.strip()), "Git failed without a message.")
    return f"Git said: {first.removeprefix('fatal: ').removeprefix('error: ')}"
