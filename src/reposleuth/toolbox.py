"""The bridge from MCP to LangGraph.

LangChain's own MCP adapter still needs version 1 of the MCP SDK. This small
bridge uses version 2: it starts RepoSleuth's server as a separate process,
lists its tools in the format that chat models expect, and passes calls on. One
connection stays open for the whole run, so a call takes milliseconds.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import Client, MCPError, StdioServerParameters
from mcp.server.mcpserver import MCPServer
from mcp_types import Tool

import reposleuth


class Toolbox:
    """The tools of one connected MCP server."""

    def __init__(self, client: Client, tools: list[Tool]) -> None:
        self._client = client
        self._tools = {tool.name: tool for tool in tools}

    @classmethod
    @asynccontextmanager
    async def open(cls, server: Path | MCPServer) -> AsyncIterator[Toolbox]:
        """Start the server for a repository and connect to it. Tests may pass a server object instead."""
        target: Any = server
        if isinstance(server, Path):
            source = str(Path(reposleuth.__file__).resolve().parents[1])
            # Only harmless variables are handed over, so the server never sees your API key.
            target = StdioServerParameters(
                command=sys.executable,
                args=["-m", "reposleuth.server", "--repo", str(server)],
                env={"PYTHONPATH": source, "PYTHONUTF8": "1"},
            )
        async with Client(target, read_timeout_seconds=180) as client:
            yield cls(client, (await client.list_tools()).tools)

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def specs(self, only: set[str] | None = None) -> list[dict[str, Any]]:
        """The tools as a chat model expects them."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": _without_titles(tool.input_schema),
                },
            }
            for tool in self._tools.values()
            if only is None or tool.name in only
        ]

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        """Run a tool. Returns its text and whether it worked."""
        if name not in self._tools:
            return f"There is no tool '{name}'. Available: {', '.join(self._tools)}", False
        try:
            result = await self._client.call_tool(name, arguments)
        except MCPError as error:
            return f"The tool failed: {error}", False
        text = "\n".join(block.text for block in result.content if block.type == "text")
        return text, not result.is_error


def _without_titles(schema: Any) -> Any:
    """Drop the generated titles. They repeat the names and cost tokens in every request."""
    if isinstance(schema, dict):
        return {k: _without_titles(v) for k, v in schema.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(schema, list):
        return [_without_titles(item) for item in schema]
    return schema
