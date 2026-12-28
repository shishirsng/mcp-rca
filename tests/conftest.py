from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from reposleuth.evals.scenarios import BY_ID, BuiltScenario, build
from reposleuth.gitrepo import GitRepo


@pytest.fixture(autouse=True)
def _no_real_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Tests never see your own keys, and never write into your folders."""
    for name in list(os.environ):
        if name.startswith(("OPENROUTER_", "MAIL_", "REPOSLEUTH_")):
            monkeypatch.delenv(name)
    monkeypatch.setattr("reposleuth.settings.PROJECT", tmp_path)
    monkeypatch.setattr("reposleuth.cli.HOME", tmp_path / "home")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)


@pytest.fixture(scope="session")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], BuiltScenario]:
    """demo('expiry-units') builds that demo repository once and hands it out."""
    built: dict[str, BuiltScenario] = {}

    def get(name: str) -> BuiltScenario:
        if name not in built:
            built[name] = build(BY_ID[name], tmp_path_factory.mktemp("demo"))
        return built[name]

    return get


class Sandbox:
    """A throwaway repository that a test can fill as it likes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.git("init", "--quiet", "--initial-branch=main")

    def git(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env |= {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                for what, value in (("NAME", "Test"), ("EMAIL", "test@example.com"))}  # fmt: skip
        safe = ("-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", "-c", "core.hooksPath=/dev/null")
        done = subprocess.run(["git", *safe, *args], cwd=self.root, env=env, capture_output=True, encoding="utf-8")
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def commit(self, message: str, files: dict[str, str | bytes | None]) -> str:
        """Write files (None deletes one), commit them, and return the commit's hash."""
        for name, content in files.items():
            path = self.root / name
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode() if isinstance(content, str) else content)
        self.git("add", "--all", "--force")
        self.git("commit", "--quiet", "--allow-empty", "--message", message)
        return self.git("rev-parse", "HEAD")

    def open(self) -> GitRepo:
        return GitRepo(self.root)


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path / "project")
