"""Attacks on the tools. Several of these worked on version 0.1."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from reposleuth.gitrepo import GitRepo, RepoError
from reposleuth.security import is_private_path, redact

FAKE_KEY = "sk-or-v1-" + "0123456789abcdef" * 4


@pytest.mark.parametrize(
    "path",
    [".env", "app/.env", ".ENV", ".env.", ".env ", ".env.production", "prod.env", ".git/config", ".GIT/config",
     "sub/.git/HEAD", "server.pem", "certs/tls.KEY", "id_rsa", "id_ed25519.pub", ".npmrc", ".aws/credentials",
     "secrets.yaml", "a\\b\\.env", "terraform.tfstate"],
)  # fmt: skip
def test_private_files_are_recognised(path: str) -> None:
    assert is_private_path(path)


@pytest.mark.parametrize(
    "path",
    ["app/config.py", ".env.example", "environment.py", ".gitignore", ".github/workflows/ci.yml", "keys.py", ""],
)
def test_normal_files_are_not_private(path: str) -> None:
    assert not is_private_path(path)


@pytest.mark.parametrize(
    "secret",
    [FAKE_KEY, "ghp_" + "a1B2" * 9, "github_pat_" + "a1B2c3" * 5, "AKIA" + "ABCDEFGH12345678",
     "xoxb-1234567890-abc", "AIza" + "a" * 35, "hf_" + "aB3" * 11],
)  # fmt: skip
def test_known_key_formats_are_blanked(secret: str) -> None:
    text = redact(f'API = "{secret}"  # used by the client')
    assert secret not in text
    assert text.endswith("# used by the client")


def test_logins_in_urls_and_private_keys_are_blanked() -> None:
    assert redact("db = postgres://admin:hunter2@db.local/app") == "db = postgres://[REDACTED]@db.local/app"
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----"
    assert "MIIEow" not in redact(f"x\n{pem}\ny")


@pytest.mark.parametrize(
    "code",
    ['SECRET_KEY = os.environ.get("SECRET_KEY", "change-me")', "task-force-one-two-three-four-five", "https://a.b/c:d@e",
     "risk-management-system-version-2"],
)  # fmt: skip
def test_ordinary_code_is_left_alone(code: str) -> None:
    assert redact(code) == code


# ---------------------------------------------------------------------- against a repository


@pytest.fixture
def repo(sandbox) -> GitRepo:
    sandbox.commit(
        "Start",
        {
            "app.py": f'import os\nKEY = "{FAKE_KEY}"\n',
            ".env": "PASSWORD=tracked-by-mistake\n",
            ".gitignore": "private.txt\nlocal.env\n",
            ".env.example": "PASSWORD=\n",
        },
    )
    sandbox.commit("Change the password", {".env": "PASSWORD=second-one\n"})
    (sandbox.root / "private.txt").write_text("ignored notes")
    (sandbox.root / "local.env").write_text("TOKEN=abc")
    return sandbox.open()


@pytest.mark.parametrize("option", ["--open-files-in-pager=", "-O"])
def test_a_search_pattern_cannot_start_a_program(repo: GitRepo, tmp_path: Path, option: str) -> None:
    marker = tmp_path / "marker"
    repo.search(f"{option}touch {marker.as_posix()} #", "*.py")
    assert not marker.exists()


@pytest.mark.parametrize("ref", ["--output=x", "-O", "", "HEAD --all", "a\nb", "no-such-branch"])
def test_a_commit_name_cannot_be_an_option(repo: GitRepo, ref: str) -> None:
    for question in (repo.show, repo.resolve, repo.diff):
        with pytest.raises(RepoError):
            question(ref)
    assert not (repo.root / "x").exists()


@pytest.mark.parametrize("glob", ["--output=x", ":(exclude)app.py", "../*", "/etc/*"])
def test_a_file_pattern_cannot_leave_the_repository(repo: GitRepo, glob: str) -> None:
    with pytest.raises(RepoError):
        repo.search("KEY", glob)


@pytest.mark.parametrize(
    "path",
    ["../outside.txt", "a/../../outside.txt", "..\\outside.txt", "/etc/passwd", ".git/config", ".git/HEAD", ".env",
     "./.env", "x/../.env", "local.env", "private.txt", "", "\0", "."],
)  # fmt: skip
def test_files_that_cannot_be_read(repo: GitRepo, path: str) -> None:
    (repo.root.parent / "outside.txt").write_text("secret")
    with pytest.raises(RepoError):
        repo.read_file(path)


def test_old_versions_of_private_files_cannot_be_read_either(repo: GitRepo) -> None:
    for question in (
        lambda: repo.read_file(".env", ref="HEAD~1"),
        lambda: repo.blame(".env"),
        lambda: repo.log(".env"),
    ):
        with pytest.raises(RepoError):
            question()


@pytest.mark.skipif(os.name == "nt", reason="making links needs special rights on Windows")
def test_links_are_followed_before_the_check(repo: GitRepo) -> None:
    outside = repo.root.parent / "outside.txt"
    outside.write_text("secret")
    (repo.root / "innocent.txt").symlink_to(outside)
    (repo.root / "notes.txt").symlink_to(repo.root / ".env")
    for name in ("innocent.txt", "notes.txt"):
        with pytest.raises(RepoError):
            repo.read_file(name)


def test_a_private_file_that_was_committed_never_shows_up(repo: GitRepo) -> None:
    answers = [
        repo.overview(),
        repo.list_files(),
        repo.search("PASSWORD"),
        repo.show("HEAD"),
        repo.show("HEAD~1"),
        repo.diff("HEAD~1"),
        repo.search_history("PASSWORD"),
    ]
    for answer in answers:
        assert "tracked-by-mistake" not in answer
        assert "second-one" not in answer
    assert ".env\n" not in repo.list_files() + "\n"


def test_keys_inside_normal_files_are_blanked_everywhere(repo: GitRepo) -> None:
    for answer in (repo.read_file("app.py"), repo.search("KEY"), repo.show("HEAD~1"), repo.blame("app.py")):
        assert "KEY" in answer
        assert FAKE_KEY not in answer


@pytest.mark.parametrize("command", ["commit", "push", "checkout", "reset", "config", "clean", "gc", "--version"])
def test_only_reading_commands_can_run(repo: GitRepo, command: str) -> None:
    with pytest.raises(RepoError, match="not allowed"):
        repo.git(command)


def test_programs_named_in_the_repository_config_are_not_started(sandbox, tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    sandbox.commit("Start", {"a.py": "x = 1\n", ".gitattributes": "*.py diff=evil\n"})
    sandbox.commit("Next", {"a.py": "x = 2\n"})
    program = f"touch {marker.as_posix()};"
    for name in ("core.fsmonitor", "diff.external", "diff.evil.textconv", "core.pager", "pager.log"):
        sandbox.git("config", name, program)
    repo = sandbox.open()
    repo.overview(), repo.list_files(), repo.log(), repo.show("HEAD"), repo.blame("a.py")
    repo.diff("HEAD~1"), repo.search("x"), repo.search_history("x = 2")
    assert not marker.exists()
