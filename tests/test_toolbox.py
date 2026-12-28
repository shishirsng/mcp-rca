"""The bridge between LangGraph and the MCP server."""

from __future__ import annotations

import asyncio
import json

from reposleuth.gitrepo import GitRepo
from reposleuth.server import create_server
from reposleuth.toolbox import Toolbox


def test_a_real_server_answers_many_calls_over_one_connection(demo) -> None:
    async def conversation() -> None:
        async with Toolbox.open(demo("expiry-units").repo) as toolbox:
            assert len(toolbox.names) == 9
            questions = [
                toolbox.call("read_file", {"path": "app/tokens.py", "start_line": n}) for n in range(1, 21)
            ]
            answers = await asyncio.gather(*questions)
            assert all(ok for _, ok in answers)
            assert "import base64" in answers[0][0]

    asyncio.run(conversation())


def test_problems_come_back_as_text_for_the_model(demo) -> None:
    async def conversation() -> None:
        async with Toolbox.open(create_server(GitRepo(demo("expiry-units").repo))) as toolbox:
            text, ok = await toolbox.call("delete_everything", {})
            assert not ok
            assert text.startswith("There is no tool 'delete_everything'. Available: repo_overview,")
            text, ok = await toolbox.call("read_file", {"path": "../../etc/passwd"})
            assert not ok
            assert "outside the repository" in text

    asyncio.run(conversation())


def test_tools_are_described_the_way_chat_models_expect(demo) -> None:
    async def conversation() -> None:
        async with Toolbox.open(create_server(GitRepo(demo("expiry-units").repo))) as toolbox:
            only = toolbox.specs({"git_show"})
            assert [spec["function"]["name"] for spec in only] == ["git_show"]
            assert only[0]["type"] == "function"
            assert "what it changed" in only[0]["function"]["description"]
            assert only[0]["function"]["parameters"]["required"] == ["commit"]
            assert '"title"' not in json.dumps(toolbox.specs())  # generated titles only cost tokens

    asyncio.run(conversation())
