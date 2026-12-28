"""The MCP server, spoken to like any other client would."""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, MCPError, StdioServerParameters

import reposleuth
from reposleuth.gitrepo import GitRepo
from reposleuth.proof import Prover, TestSpec
from reposleuth.server import create_server, main

READING = {
    "repo_overview", "list_files", "search_code", "read_file",
    "git_blame", "git_log", "git_show", "git_diff", "search_history",
}  # fmt: skip
TESTING = {"prove_commit", "find_breaking_commit"}


def talk(target: Any, conversation: Callable[[Client], Awaitable[Any]], **options: Any) -> Any:
    async def run() -> Any:
        async with Client(target, **options) as client:
            return await conversation(client)

    return asyncio.run(run())


def process(built, with_test: bool = True) -> StdioServerParameters:
    """The server as a separate program, which is how Claude or Cursor start it."""
    args = ["-m", "reposleuth.server", "--repo", str(built.repo)]
    if with_test:
        args += ["--test", built.test_command, "--with-file", str(built.test_file)]
    source = str(Path(reposleuth.__file__).parents[1])
    return StdioServerParameters(command=sys.executable, args=args, env={"PYTHONPATH": source})


@pytest.mark.parametrize("mode", ["2026-07-28", "legacy"])
def test_new_and_old_clients_can_use_it(demo, mode: str) -> None:
    built = demo("expiry-units")

    async def conversation(client: Client) -> None:
        assert {tool.name for tool in (await client.list_tools()).tools} == READING | TESTING
        answer = await client.call_tool("git_blame", {"path": "app/tokens.py", "start_line": 21, "end_line": 21})
        assert not answer.is_error
        assert built.culprit[:12] in answer.content[0].text

        steps: list[str] = []

        async def progress(_done: float, _total: float | None, message: str | None) -> None:
            steps.append(message or "")

        proof = await client.call_tool("prove_commit", {"commit": built.culprit}, progress_callback=progress)
        assert proof.structured_content["status"] == "proven"
        assert any("fails" in step for step in steps)
        found = await client.call_tool("find_breaking_commit", {})
        assert found.structured_content["commit"] == built.culprit

    talk(process(built), conversation, mode=mode)


def test_tests_can_only_run_if_you_allowed_it(demo) -> None:
    built = demo("expiry-units")

    async def conversation(client: Client) -> None:
        assert {tool.name for tool in (await client.list_tools()).tools} == READING
        assert (await client.call_tool("prove_commit", {"commit": "HEAD"})).is_error

    talk(create_server(GitRepo(built.repo)), conversation)


def test_tools_describe_themselves(demo) -> None:
    built = demo("expiry-units")
    repo = GitRepo(built.repo)
    prover = Prover(repo, TestSpec(built.test_command, (built.test_file,)))

    async def conversation(client: Client) -> None:
        for tool in (await client.list_tools()).tools:
            assert tool.description, tool.name
            assert tool.annotations.read_only_hint == (tool.name in READING), tool.name
            assert tool.annotations.destructive_hint is False
            assert "ctx" not in tool.input_schema["properties"]

    talk(create_server(repo, prover), conversation)
    prover.close()


def test_mistakes_come_back_as_errors_the_model_can_read(demo) -> None:
    async def conversation(client: Client) -> None:
        for name, arguments, text in (
            ("read_file", {"path": "../../etc/passwd"}, "outside the repository"),
            ("read_file", {"path": ".git/config"}, "private"),
            ("read_file", {"path": "tokens.py"}, "Did you mean app/tokens.py"),
            ("git_show", {"commit": "0" * 40}, "no commit"),
            ("search_code", {"pattern": "("}, "literal"),
            ("read_file", {}, "path"),
        ):
            answer = await client.call_tool(name, arguments)
            assert answer.is_error, name
            assert text in answer.content[0].text

    talk(create_server(GitRepo(demo("expiry-units").repo)), conversation)


def test_resources_and_prompt(demo) -> None:
    async def conversation(client: Client) -> None:
        overview = await client.read_resource("repo://overview")
        assert "Newest commits" in overview.contents[0].text
        file = await client.read_resource("repo://file/app/text.py")
        assert "clean_email" in file.contents[0].text
        for secret in ("repo://file/.git/config", "repo://file/../../etc/passwd"):
            with pytest.raises(MCPError):
                await client.read_resource(secret)
        prompt = await client.get_prompt("investigate_bug", {"symptom": "login is slow"})
        assert "login is slow" in prompt.messages[0].content.text

    talk(create_server(GitRepo(demo("expiry-units").repo)), conversation)


def test_over_http(demo) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    setup = process(demo("expiry-units"), with_test=False)
    program = [setup.command, *setup.args, "--transport", "http", "--port", str(port)]
    server = subprocess.Popen(program, env=os.environ | setup.env, stderr=subprocess.DEVNULL)

    async def conversation(client: Client) -> None:
        assert {tool.name for tool in (await client.list_tools()).tools} == READING
        assert "Branch: main" in (await client.call_tool("repo_overview", {})).content[0].text

    try:
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        talk(f"http://127.0.0.1:{port}/mcp", conversation)
    finally:
        server.terminate()
        server.wait(10)


def test_a_wrong_start_is_explained(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--repo", str(tmp_path)]) == 2
    assert "not a Git repository" in capsys.readouterr().err
