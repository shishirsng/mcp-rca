"""A stand-in for the model that plays back prepared answers.

The tests use it, and so does ``reposleuth demo --offline``. Everything else is
real: the MCP server, Git, the test runs, the fix and the report.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

_ids = itertools.count(1)

Turn = AIMessage | Exception | Callable[[list[BaseMessage]], AIMessage]


def call(*calls: tuple[str, dict[str, Any]], text: str = "", cost: float | None = 0.0) -> AIMessage:
    """A model turn that calls tools."""
    return AIMessage(
        content=text,
        tool_calls=[{"name": name, "args": args, "id": f"call_{next(_ids)}"} for name, args in calls],
        usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        response_metadata={
            "model_name": "playback (no AI)",
            **({"openrouter_cost": [cost]} if cost is not None else {}),
        },
    )


def say(text: str) -> AIMessage:
    """A model turn that is only text."""
    return call(text=text)


class PlaybackModel(BaseChatModel):
    """Plays back prepared turns and remembers what it was sent."""

    turns: list[Any]
    seen: list[list[BaseMessage]]
    offered: list[list[str]]

    def __init__(self, turns: Sequence[Turn]) -> None:
        super().__init__(turns=list(turns), seen=[], offered=[])  # type: ignore[call-arg]

    @property
    def _llm_type(self) -> str:
        return "playback"

    def bind_tools(self, tools: Sequence[Any], **_: Any) -> PlaybackModel:  # type: ignore[override]
        self.offered.append([tool["function"]["name"] for tool in tools])
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **_: Any,
    ) -> ChatResult:
        self.seen.append(messages)
        _check_protocol(messages)
        if not self.turns:
            raise AssertionError("The script is over, but the agent asked for another turn.")
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        message = turn(messages) if callable(turn) else turn
        return ChatResult(generations=[ChatGeneration(message=message)])


def demo_turns(culprit: str) -> list[Turn]:
    """What a good investigator would do with the ``secret-rename`` demo, step by step."""
    return [
        call(
            ("search_code", {"pattern": "401"}),
            ("read_file", {"path": "app/tokens.py"}),
            text="A 401 right after login means that a fresh token is refused. Either it expires at once, or it "
            "is signed with one key and checked with another.",
        ),
        call(
            ("search_code", {"pattern": "JWT_SECRET|SECRET_KEY"}),
            ("git_blame", {"path": "app/tokens.py", "start_line": 19, "end_line": 32}),
            text="The token is signed with SECRET_KEY but checked with JWT_SECRET. Who changed only one of them?",
        ),
        call(("git_show", {"commit": culprit[:12]})),
        call(
            (
                "submit_finding",
                {
                    "status": "found",
                    "root_cause": "The setting JWT_SECRET was renamed to SECRET_KEY, but only the code that signs "
                    "a token was changed. The code that checks a token still asks for JWT_SECRET, gets an "
                    "empty value, and so refuses every token.",
                    "commit": culprit[:12],
                    "files": ["app/config.py", "app/tokens.py"],
                    "evidence": [
                        {
                            "path": "app/tokens.py",
                            "quote": 'return payload + "." + _sign(payload, config.get("SECRET_KEY"))',
                            "why": "Signing uses the new name",
                        },
                        {
                            "path": "app/tokens.py",
                            "quote": 'if signature != _sign(payload, config.get("JWT_SECRET")):',
                            "why": "Checking still uses the old name",
                        },
                    ],
                    "fix_idea": "Use SECRET_KEY when checking a token too.",
                },
            )
        ),
        call(
            (
                "submit_fix",
                {
                    "explanation": "Check tokens with SECRET_KEY, the same setting that signs them.",
                    "edits": [
                        {
                            "path": "app/tokens.py",
                            "find": 'if signature != _sign(payload, config.get("JWT_SECRET")):',
                            "replace": 'if signature != _sign(payload, config.get("SECRET_KEY")):',
                        }
                    ],
                },
            )
        ),
    ]


def _check_protocol(messages: list[BaseMessage]) -> None:
    """Real providers reject a conversation in which a tool call has no answer, so the fake does too."""
    open_calls: set[str] = set()
    for message in messages:
        if message.type == "tool":
            open_calls.discard(message.tool_call_id)  # type: ignore[attr-defined]
            continue
        if open_calls:
            raise AssertionError(f"Tool calls without an answer: {open_calls}")
        if isinstance(message, AIMessage):
            calls = [*message.tool_calls, *message.invalid_tool_calls]
            open_calls = {str(item["id"]) for item in calls}
    if open_calls:
        raise AssertionError(f"Tool calls without an answer: {open_calls}")
