"""The commands, the way you type them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import reposleuth
from reposleuth.cli import main
from reposleuth.report import load_all

SOURCE = Path(reposleuth.__file__).parents[1]
PROJECT = SOURCE.parent


def test_offline_demo(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["demo", "--offline"]) == 0
    out = capsys.readouterr().out
    for part in (
        "answers are prepared",
        "Proven: commit",
        "2 of 2 quotes",
        "The failing test passes",
        "No one is here",
    ):
        assert part in out
    case = load_all(tmp_path / "reports")[0]
    assert case.verdict == "proven"
    assert case.fixed
    assert not case.fix.applied


def test_mail_preview_of_a_case_and_of_all_fixes(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["mail"]) == 2
    assert "Email is not set up yet" in capsys.readouterr().err
    assert main(["mail", "--preview"]) == 2
    assert "no cases" in capsys.readouterr().err
    main(["demo", "--offline"])
    main(["demo", "--offline"])
    capsys.readouterr()
    assert main(["mail", "--preview"]) == 0
    assert "Tested fix ready: Users get a 401" in capsys.readouterr().out
    assert main(["mail", "--all-fixes", "--preview"]) == 0
    assert "All fixes so far (2)" in capsys.readouterr().out
    assert "JWT_SECRET" in (tmp_path / "reports" / "all-fixes-email.html").read_text(encoding="utf-8")


def test_mail_is_not_sent_without_a_yes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["demo", "--offline"])
    monkeypatch.setenv("MAIL_USER", "me@gmail.com")
    monkeypatch.setenv("MAIL_PASSWORD", "x")
    monkeypatch.setattr("reposleuth.mailer.send", lambda *_: pytest.fail("sent"))
    assert main(["mail"]) == 1
    assert "Not sent" in capsys.readouterr().out
    monkeypatch.setattr("reposleuth.mailer.send", lambda message, _mail: f"sent to {message['To']}")
    assert main(["mail", "--yes", "--to", "you@example.com"]) == 0
    assert "sent to you@example.com" in capsys.readouterr().out


def test_email_problems_show_up_before_the_investigation(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert main(["demo", "--offline", "--email"]) == 2
    assert "Email is not set up yet" in capsys.readouterr().err
    assert not (tmp_path / "reports").exists()


def test_mail_after_each_investigation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in (("MAIL_USER", "me@gmail.com"), ("MAIL_PASSWORD", "x"), ("MAIL_AUTO", "true")):
        monkeypatch.setenv(name, value)
    sent = []
    monkeypatch.setattr("reposleuth.mailer.send", lambda message, _mail: sent.append(message) or "Email sent")
    main(["demo", "--offline"])
    main(["demo", "--offline", "--no-email"])
    assert [message["To"] for message in sent] == ["me@gmail.com"]


def test_apply_a_saved_fix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["demo", "--offline"])
    case = load_all(tmp_path / "reports")[0]
    repo = tmp_path / "home" / "demo" / "secret-rename" / "web-shop"
    file = repo / "app" / "tokens.py"
    assert main(["apply", case.id, "--repo", str(repo)]) == 1  # nobody said yes
    assert file.read_text().count("JWT_SECRET") == 1
    monkeypatch.setattr("reposleuth.cli._ask", lambda _question: True)
    assert main(["apply", case.id, "--repo", str(repo)]) == 0
    assert file.read_text().count("JWT_SECRET") == 0
    assert load_all(tmp_path / "reports")[0].fix.applied
    assert main(["apply", "nonsense", "--repo", str(repo)]) == 2


def test_no_ai_works_without_a_key(demo, capsys: pytest.CaptureFixture[str]) -> None:
    built = demo("removed-check")
    words = ["investigate", "Why?", "--repo", str(built.repo), "--no-ai", "--good", "HEAD~7"]
    assert main([*words, "--test", built.test_command, "--with-file", str(built.test_file)]) == 0
    out = capsys.readouterr().out
    assert f"Proven: commit {built.culprit[:12]} broke it" in out
    assert "0 model calls" in out
    assert "no cost" in out
    assert main(words) == 2
    assert "a test is needed" in capsys.readouterr().err


def test_wrong_input_is_explained(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["investigate", "Why?", "--repo", str(tmp_path)]) == 2
    assert "not a Git repository" in capsys.readouterr().err
    assert main(["demo", "nope"]) == 2
    assert "Choose from" in capsys.readouterr().err
    assert main(["demo"]) == 2
    assert "OPENROUTER_API_KEY is not set" in capsys.readouterr().err


def test_doctor(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "TODO  API key" in out
    assert "started and answered, 9 tools" in out
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    assert main(["doctor"]) == 0


def test_eval_baseline(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["eval", "--baseline", "--only", "removed-check", "--only", "no-answer"]) == 0
    table = (tmp_path / "results" / "demo.md").read_text(encoding="utf-8")
    assert "| removed-check | position 1 |" in table
    assert "has not been measured" in table
    assert json.loads((tmp_path / "results" / "demo.json").read_text())["runs"] == []


def test_eval_search_needs_no_model(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["eval", "--search", "--only", "removed-check", "--only", "no-answer"]) == 0
    table = (tmp_path / "results" / "demo.md").read_text(encoding="utf-8")
    assert "| Search with the failing test, no AI | 1 of 1 | - | $0 |" in table
    assert "| removed-check | position 1 | right |" in table
    with pytest.raises(SystemExit):
        main(["eval", "--search", "--no-test"])


@pytest.mark.skipif(not (PROJECT / "agent.py").exists(), reason="only in a checkout of the project")
@pytest.mark.parametrize("script", ["agent.py", "server.py", "run_eval.py", "make_fixture.py"])
def test_the_old_commands_still_start(script: str, tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"} | {
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
    }
    done = subprocess.run(
        [sys.executable, str(PROJECT / script), "--help"], cwd=tmp_path, env=env, capture_output=True
    )
    assert done.returncode == 0, done.stderr.decode()
