"""The documents, the versions and the package must fit the code."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

import reposleuth
from reposleuth.agent import Options, Sleuth, State
from reposleuth.cli import _parser
from reposleuth.evals import django
from reposleuth.gitrepo import GitRepo
from reposleuth.proof import Prover, TestSpec
from reposleuth.server import create_server

PROJECT = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not (PROJECT / "README.md").exists(), reason="only in a checkout of the project")


def read(name: str) -> str:
    return (PROJECT / name).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def drawing() -> ModuleType:
    """The script that draws the pictures in the README."""
    spec = importlib.util.spec_from_file_location("draw", PROJECT / "docs" / "images" / "draw.py")
    module = sys.modules["draw"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def ways() -> set[tuple[str, str]]:
    """Every arrow in the real graph."""
    graph = Sleuth("q", None, None, None, None, Options(), "1").build().get_graph()  # type: ignore[arg-type]
    ends = {"__start__", "__end__"}
    return {(edge.source, edge.target) for edge in graph.edges if not {edge.source, edge.target} & ends}


def test_one_version_everywhere() -> None:
    version = tomllib.loads(read("pyproject.toml"))["project"]["version"]
    manifest = json.loads(read("server.json"))
    assert reposleuth.__version__ == version == manifest["version"] == manifest["packages"][0]["version"]
    assert f"\n## {version}\n" in read("CHANGELOG.md")


def test_the_registry_accepts_the_manifest() -> None:
    manifest = json.loads(read("server.json"))
    assert len(manifest["description"]) <= 100
    assert f"mcp-name: {manifest['name']} -->" in read("README.md")


def test_the_readme_lists_every_tool(demo) -> None:
    built = demo("expiry-units")
    repo = GitRepo(built.repo)
    with Prover(repo, TestSpec(built.test_command, (built.test_file,))) as prover:
        tools = {tool.name for tool in create_server(repo, prover)._tool_manager.list_tools()}
    table = read("README.md").split("| Tool | What it does |")[1].split("\n\n")[0]
    assert set(re.findall(r"^\| `(\w+)`", table, re.MULTILINE)) == tools


def test_every_command_in_the_documents_exists() -> None:
    parser = _parser()
    commands = parser._subparsers._group_actions[0].choices
    for name in ("README.md", "CHANGELOG.md", "docs/PUBLISHING.md", "docs/ARCHITECTURE.md"):
        text = read(name).replace("`\n    ", " ")  # PowerShell continues a line with `
        for command, rest in re.findall(r"^(?:.*`)?reposleuth ([a-z]+)([^`\n#]*)", text, re.MULTILINE):
            assert command in commands, f"{name}: reposleuth {command}"
            if command == "serve":
                continue
            options = {option for action in commands[command]._actions for option in action.option_strings}
            for option in re.findall(r"(?<= )--[a-z-]+", re.sub(r'"[^"]*"', "", rest)):
                assert option in options, f"{name}: reposleuth {command} {option}"


def test_the_picture_of_the_architecture_fits_the_graph(drawing: ModuleType, ways) -> None:
    """If this fails, correct STEPS and ARROWS in docs/images/draw.py and run it again."""
    assert set(drawing.STEPS) == {step for way in ways for step in way}
    assert {(arrow.source, arrow.target) for arrow in drawing.ARROWS} <= ways
    table = dict(re.findall(r"^\| `(\w+)` \| (AI|code|you) \|", read("README.md"), re.MULTILINE))
    assert table == {name: "AI" if step.who == "AI" else step.who.lower() for name, step in drawing.STEPS.items()}


def test_the_picture_of_the_problem_is_a_real_history(drawing: ModuleType, demo) -> None:
    built = demo("secret-rename")
    repo = GitRepo(built.repo)
    with Prover(repo, TestSpec(built.test_command, (built.test_file,))) as prover:
        for sha, subject, passes in drawing.HISTORY:
            commit = repo.commit(sha)
            assert commit.subject == subject
            assert prover.run_at(commit.sha).outcome == ("passes" if passes else "fails")


def test_the_numbers_in_the_readme_come_from_the_benchmark() -> None:
    distances = [bug["commits_since"] for bug in django.load()]
    text = " ".join(read("README.md").split())
    assert text.count(f"{min(distances)} to {max(distances):,} commits") == 2
    assert f"in the {len(distances)} Django bugs" in text


def test_the_architecture_page_is_complete(ways) -> None:
    page = read("docs/ARCHITECTURE.md")
    listed = re.findall(
        r"^\| `(\w+)` \| `(\w+)` \|", page.split("## Every way through the graph")[1], re.MULTILINE
    )
    assert sorted(listed) == sorted(ways)
    fields = page.split("## The state")[1].split("\n## ")[0]
    assert {name for name in State.__annotations__ if f"`{name}`" not in fields} == set()


def test_the_code_in_the_readme_is_the_real_code() -> None:
    code = read("src/reposleuth/agent.py")
    for block in re.findall(r"```python\n(.*?)```", read("README.md"), re.DOTALL):
        for line in filter(None, block.splitlines()):
            assert line.strip() in code


def test_the_example_settings_are_the_ones_that_are_read() -> None:
    used = set(re.findall(r'"((?:MAIL|OPENROUTER|REPOSLEUTH)_[A-Z_]+)"', "".join(
        file.read_text(encoding="utf-8") for file in (PROJECT / "src").rglob("*.py")
    )))  # fmt: skip
    named = set(re.findall(r"^#? ?((?:MAIL|OPENROUTER|REPOSLEUTH)_[A-Z_]+)=", read(".env.example"), re.MULTILINE))
    assert named == used


def test_links_between_documents_work() -> None:
    def headings(name: str) -> set[str]:
        """The addresses that GitHub gives to the headings."""
        titles = re.findall(r"^#+ (.+)$", re.sub(r"```.*?```", "", read(name), flags=re.DOTALL), re.MULTILINE)
        return {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in titles}

    for name in ("README.md", "docs/ARCHITECTURE.md", "docs/SECURITY.md", "docs/PUBLISHING.md"):
        text, folder = read(name), (PROJECT / name).parent
        for link in re.findall(r"\]\((?!https?://)([^)]+)\)|(?:src|srcset)=\"([^\"]+)\"", text):
            target, _, heading = "".join(link).partition("#")
            assert (folder / target).exists(), f"{name}: {target}"
            page = (folder / target).resolve().relative_to(PROJECT.resolve()).as_posix() if target else name
            assert not heading or heading in headings(page), f"{name}: #{heading}"


def test_no_secret_is_in_the_project() -> None:
    from reposleuth.security import REDACTED, redact

    for file in PROJECT.rglob("*"):
        inside = {part for part in file.relative_to(PROJECT).parts}
        if inside & {".git", ".venv", "reports", "traces", "fixture_repo", "tests"} or file.name == ".env":
            continue
        if file.suffix in {".py", ".md", ".json", ".toml", ".yml", ".example"}:
            text = file.read_text(encoding="utf-8")
            assert redact(text).count(REDACTED) <= text.count(REDACTED), file
