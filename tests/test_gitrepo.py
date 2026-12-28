from __future__ import annotations

from pathlib import Path

import pytest

from reposleuth.gitrepo import MAX_MATCHES, GitRepo, RepoError


def test_search_understands_alternatives(demo) -> None:
    """Version 0.1 found nothing for 'a|b', and agents almost always search like that."""
    repo = GitRepo(demo("secret-rename").repo)
    found = repo.search("JWT_SECRET|SECRET_KEY")
    assert "app/config.py:5:" in found
    assert "app/tokens.py:24:" in found
    assert "app/tokens.py:30:" in found


def test_search_options(demo) -> None:
    repo = GitRepo(demo("secret-rename").repo)
    assert "app/tokens.py:21:" in repo.search(r"timedelta\(\w+=")
    assert "No matches" in repo.search("INVALIDTOKEN")
    assert "InvalidToken" in repo.search("INVALIDTOKEN", ignore_case=True)
    assert "config.get(" in repo.search("config.get(", literal=True)
    assert "app/" not in repo.search("shop", glob="*.md")
    assert "app/orders.py" in repo.search("config", glob="app/**/*.py")
    with pytest.raises(RepoError, match="literal"):
        repo.search("config.get(")


def test_search_limits_long_answers(sandbox) -> None:
    sandbox.commit("Start", {"many.txt": "hit\n" * 500, "wide.txt": "hit " + "x" * 5000})
    answer = sandbox.open().search("hit")
    assert answer.count("\n") == MAX_MATCHES
    assert "451 more matches" in answer
    assert len(answer) < 5000


def test_search_sees_new_files_that_are_not_committed(sandbox) -> None:
    sandbox.commit("Start", {"a.py": "x = 1\n"})
    (sandbox.root / "b.py").write_text("brand_new = 1\n")
    assert "b.py:1:" in sandbox.open().search("brand_new")


def test_long_files_can_be_read_to_the_end(sandbox) -> None:
    """Version 0.1 could never show anything after line 200."""
    sandbox.commit("Start", {"long.txt": "".join(f"line {n}\n" for n in range(1, 1001))})
    repo = sandbox.open()
    first = repo.read_file("long.txt")
    assert "lines 1-300 of 1000.  Next: start_line=301" in first
    assert "  300| line 300" in first
    assert "line 301" not in first
    last = repo.read_file("long.txt", start_line=901)
    assert " 1000| line 1000" in last
    assert "Next" not in last
    assert repo.read_file("long.txt", 5, 6).splitlines()[1:] == ["    5| line 5", "    6| line 6"]
    with pytest.raises(RepoError, match="only 1000 lines"):
        repo.read_file("long.txt", 1001)


def test_reading_an_older_version(demo) -> None:
    built = demo("secret-rename")
    repo = GitRepo(built.repo)
    assert '"SECRET_KEY"' in repo.read_file("app/config.py")
    assert '"JWT_SECRET"' in repo.read_file("app/config.py", ref=f"{built.culprit}~1")


def test_line_endings_and_odd_characters(sandbox) -> None:
    sandbox.commit(
        "Start", {"win.txt": b"one\r\ntwo\r\n", "page.txt": "a\x0cb\nc\u2028d\n", "latin.txt": b"caf\xe9\n"}
    )
    repo = sandbox.open()
    assert "of 2." in repo.read_file("win.txt")
    assert "\r" not in repo.read_file("win.txt")
    assert "of 2." in repo.read_file("page.txt")  # same line numbers as Git and editors use
    assert "caf\ufffd" in repo.read_file("latin.txt")


def test_helpful_errors(sandbox) -> None:
    sandbox.commit("Start", {"app/auth.py": "x\n", "logo.png": b"\x89PNG\0\0", "empty.txt": ""})
    repo = sandbox.open()
    with pytest.raises(RepoError, match=r"Did you mean app/auth\.py"):
        repo.read_file("auth.py")
    with pytest.raises(RepoError, match="folder"):
        repo.read_file("app")
    with pytest.raises(RepoError, match="not a text file"):
        repo.read_file("logo.png")
    assert "is empty" in repo.read_file("empty.txt")


def test_names_with_spaces_and_accents(sandbox) -> None:
    sandbox.commit("Start", {"my docs/naïve file.txt": "hello\n"})
    repo = sandbox.open()
    assert "my docs/naïve file.txt" in repo.list_files()
    assert "hello" in repo.read_file("my docs/naïve file.txt")
    assert "my docs/naïve file.txt:1:" in repo.search("hello")
    assert "hello" in repo.blame("my docs/naïve file.txt")
    assert "naïve file.txt" in repo.show("HEAD")


def test_blame_names_the_commit_behind_a_line(demo) -> None:
    built = demo("expiry-units")
    answer = GitRepo(built.repo).blame("app/tokens.py", 21, 21)
    assert answer.splitlines()[1].startswith(built.culprit[:12])
    assert "Simplify token lifetime handling" in answer


def test_blame_ignores_changes_to_spacing(sandbox) -> None:
    first = sandbox.commit("Write it", {"a.py": "if x:\n  y = 1\n"})
    sandbox.commit("Reformat", {"a.py": "if x:\n    y = 1\n"})
    assert sandbox.open().blame("a.py", 2, 2).splitlines()[1].startswith(first[:12])


def test_deleted_code_can_be_found_in_the_history(demo) -> None:
    built = demo("removed-check")
    repo = GitRepo(built.repo)
    assert "user.disabled" not in repo.read_file("app/api.py")
    newest = repo.search_history("user.disabled").splitlines()[1]
    assert newest.startswith(built.culprit[:12])


def test_history_follows_a_renamed_file(sandbox) -> None:
    body = "".join(f"line {n}\n" for n in range(30))
    sandbox.commit("Create it", {"old.py": body})
    sandbox.commit("Rename it", {"old.py": None, "new.py": body})
    assert "Create it" in sandbox.open().log("new.py")


def test_log_paging(sandbox) -> None:
    for n in range(5):
        sandbox.commit(f"Commit {n}", {"n.txt": str(n)})
    repo = sandbox.open()
    assert [line.split()[-1] for line in repo.log(max_count=2).splitlines()[:2]] == ["4", "3"]
    assert "skip=2" in repo.log(max_count=2)
    assert "Commit 2" in repo.log(max_count=2, skip=2)


def test_show_covers_first_commits_merges_and_single_files(sandbox) -> None:
    first = sandbox.commit("First", {"a.txt": "a\n", "b.txt": "b\n"})
    sandbox.git("checkout", "--quiet", "-b", "side")
    sandbox.commit("On the side", {"side.txt": "side\n"})
    sandbox.git("checkout", "--quiet", "main")
    sandbox.commit("On main", {"main.txt": "main\n"})
    sandbox.git("merge", "--quiet", "--no-ff", "-m", "Merge side", "side")
    repo = sandbox.open()
    assert "+a" in repo.show(first)
    assert "+b" not in repo.show(first, "a.txt")
    merge = repo.show("HEAD")
    assert "compared with its first parent" in merge
    assert "+side" in merge
    assert repo.files_changed("HEAD") == ["side.txt"]
    assert "It changed: a.txt, b.txt" in repo.show(first, "c.txt")


def test_long_diffs_are_paged(sandbox) -> None:
    sandbox.commit("Big", {"big.txt": "".join(f"row {n}\n" for n in range(2000))})
    repo = sandbox.open()
    page = repo.show("HEAD")
    assert "start_line=401 for more" in page
    assert "+row 1990" in repo.show("HEAD", start_line=1900)


def test_diff_between_two_versions(demo) -> None:
    answer = GitRepo(demo("expiry-units").repo).diff("HEAD~6")
    assert "Simplify token lifetime handling" in answer
    assert "+    expires = now + timedelta(seconds=" in answer


def test_overview(demo) -> None:
    answer = GitRepo(demo("expiry-units").repo).overview()
    for part in ("Branch: main", "14 commits since 2024-06-03", ".py (12)", "app/ (10 files)", "Newest commits:"):
        assert part in answer


def test_big_repositories_are_listed_by_folder(sandbox) -> None:
    sandbox.commit("Many", {f"pkg{n % 3}/sub/file{n}.py": "" for n in range(300)})
    repo = sandbox.open()
    answer = repo.list_files()
    assert "300 files" in answer
    assert "pkg0/  (100 files)" in answer
    assert "pkg1/sub/file1.py" in repo.list_files("pkg1")
    assert repo.list_files(glob="pkg2/**/file29?.py").splitlines() == [
        "pkg2/sub/file290.py", "pkg2/sub/file293.py", "pkg2/sub/file296.py", "pkg2/sub/file299.py"
    ]  # fmt: skip


def test_opening_a_repository(sandbox, tmp_path: Path) -> None:
    with pytest.raises(RepoError, match="no commits"):
        sandbox.open()
    sandbox.commit("Start", {"sub/a.txt": "a"})
    assert GitRepo(sandbox.root / "sub").root == sandbox.root.resolve()
    with pytest.raises(RepoError, match="no folder"):
        GitRepo(tmp_path / "missing")
    (tmp_path / "plain").mkdir()
    with pytest.raises(RepoError, match="not a Git repository"):
        GitRepo(tmp_path / "plain")


def test_running_inside_a_git_hook(sandbox, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Git sets GIT_DIR for hooks. RepoSleuth must still open the repository it was given."""
    sandbox.commit("Start", {"a.txt": "a"})
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert "a.txt" in sandbox.open().list_files()


def test_slow_commands_end_with_advice(demo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = GitRepo(demo("expiry-units").repo)
    monkeypatch.setattr(repo, "timeout", 0.00001)
    with pytest.raises(RepoError, match="Narrow it down"):
        repo.search("x")
