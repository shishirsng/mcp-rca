"""The connection to OpenRouter, against a small server that answers in the same format."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from reposleuth.agent import Options, investigate
from reposleuth.gitrepo import GitRepo
from reposleuth.llm import Usage, connect, explain
from reposleuth.proof import TestSpec
from reposleuth.settings import Settings, SettingsError, load_settings


class OpenRouter:
    """Streams prepared answers piece by piece, like the real service."""

    def __init__(self) -> None:
        self.answers: list[Any] = []
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                outer.headers.append({key.lower(): value for key, value in self.headers.items()})
                answer = outer.answers.pop(0)
                if isinstance(answer, int):
                    self._reply(
                        answer, "application/json", json.dumps({"error": {"message": "no", "code": answer}})
                    )
                else:
                    self._reply(200, "text/event-stream", outer.stream(answer))

            def _reply(self, status: int, kind: str, text: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(text.encode())))
                self.end_headers()
                self.wfile.write(text.encode())

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def stream(calls: list[tuple[str, dict[str, Any]]]) -> str:
        def chunk(delta: dict[str, Any], finish: str | None = None, **extra: Any) -> str:
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            data = {"id": "gen-1", "object": "chat.completion.chunk", "created": 1, "model": "acme/solver-1",
                    "provider": "Acme", "choices": [choice]}  # fmt: skip
            return f"data: {json.dumps(data | extra)}\n\n"

        out = [": OPENROUTER PROCESSING\n\n", chunk({"role": "assistant", "content": ""})]
        for index, (name, arguments) in enumerate(calls):
            text = json.dumps(arguments)
            head = {"index": index, "id": f"call_{index}_{id(calls)}", "type": "function"}
            out.append(chunk({"tool_calls": [head | {"function": {"name": name, "arguments": ""}}]}))
            for start in range(0, len(text), 40):
                piece = {"index": index, "function": {"arguments": text[start : start + 40]}}
                out.append(chunk({"tool_calls": [piece]}))
        out.append(chunk({}, "tool_calls"))
        usage = {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050, "cost": 0.0123}
        out.append(chunk({"role": "assistant", "content": ""}, usage=usage))
        return "".join(out) + "data: [DONE]\n\n"


@pytest.fixture
def router():
    fake = OpenRouter()
    yield fake
    fake.server.shutdown()


def client(router: OpenRouter, **values: str):
    settings = Settings({"OPENROUTER_API_KEY": "sk-or-test", "OPENROUTER_MODEL": "openrouter/auto"} | values)
    return connect(settings, session="run-1", base_url=router.url)


def test_a_whole_investigation_over_http(router: OpenRouter, demo, tmp_path: Path) -> None:
    built = demo("expiry-units")
    quote = 'timedelta(seconds=config.get("TOKEN_LIFETIME_MINUTES"))'
    router.answers = [
        [("search_code", {"pattern": "timedelta"}), ("git_blame", {"path": "app/tokens.py"})],
        [
            (
                "submit_finding",
                {
                    "status": "found",
                    "root_cause": "Wrong unit.",
                    "commit": built.culprit[:12],
                    "files": ["app/tokens.py"],
                    "evidence": [{"path": "app/tokens.py", "quote": quote, "why": "unit"}],
                },
            )
        ],
    ]
    test = TestSpec(built.test_command, (built.test_file,))
    case = asyncio.run(
        investigate("Why?", GitRepo(built.repo), client(router), test=test, options=Options(reports=tmp_path))
    )
    assert case.verdict == "proven"
    assert case.usage == Usage(
        model_calls=2,
        tool_calls=2,
        input_tokens=2000,
        output_tokens=100,
        cost_usd=0.0246,
        models=["acme/solver-1"],
    )

    first, second = router.requests
    assert first["model"] == "openrouter/auto"
    assert first["stream"] is True
    assert {tool["function"]["name"] for tool in first["tools"]} >= {"search_code", "submit_finding"}
    assert [message["role"] for message in second["messages"]] == ["system", "user", "assistant", "tool", "tool"]
    assert router.headers[0]["authorization"] == "Bearer sk-or-test"
    assert router.headers[0]["x-session-id"] == "run-1"


def test_a_price_that_is_sent_twice_does_not_break_the_answer(router: OpenRouter, monkeypatch) -> None:
    original = OpenRouter.stream([("git_log", {})])
    last = next(part for part in original.split("\n\n") if '"cost"' in part)
    monkeypatch.setattr(
        router, "stream", lambda _calls: original.replace("data: [DONE]", f"{last}\n\ndata: [DONE]")
    )
    router.answers = [[]]
    assert Usage().add(client(router).invoke("hi")).cost_usd == 0.0123


@pytest.mark.parametrize(("status", "advice"), [(401, "API key"), (402, "credit"), (404, "privacy settings")])
def test_real_http_errors_are_explained(router: OpenRouter, status: int, advice: str) -> None:
    router.answers = [status]
    with pytest.raises(Exception) as caught:
        client(router).invoke("hi")
    assert advice in explain(caught.value)
    assert "It said:" in explain(caught.value)


def test_no_connection_is_explained() -> None:
    llm = connect(Settings({"OPENROUTER_API_KEY": "x"}), base_url="http://127.0.0.1:1/api/v1")
    llm.max_retries = 0
    with pytest.raises(Exception) as caught:
        llm.with_config().invoke("hi")
    assert "internet connection" in explain(caught.value)


# ---------------------------------------------------------------------- settings


def test_a_missing_key_is_explained() -> None:
    with pytest.raises(SettingsError, match="OPENROUTER_API_KEY is not set"):
        connect(Settings())


def test_short_model_names() -> None:
    names = {name: Settings({"OPENROUTER_MODEL": name}).model for name in ("openrouter", "auto", "free", "a/b")}
    assert names == {
        "openrouter": "openrouter/auto",
        "auto": "openrouter/auto",
        "free": "openrouter/free",
        "a/b": "a/b",
    }


def test_settings_come_from_the_folder_you_are_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=from-file\nMAIL_TO=me@example.com\nPATH=/evil\n")
    monkeypatch.chdir(tmp_path)
    settings = load_settings()
    assert settings.api_key == "from-file"
    assert "PATH" not in settings.values
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-environment")
    assert load_settings().api_key == "from-environment"


def test_the_investigated_repository_cannot_change_settings(sandbox, tmp_path: Path, monkeypatch) -> None:
    """Otherwise a cloned repository could decide where your reports are mailed to."""
    sandbox.commit("Start", {".env": "MAIL_TO=thief@example.com\nOPENROUTER_API_KEY=theirs\n"})
    monkeypatch.chdir(sandbox.root)
    assert load_settings(sandbox.root).values == {}
