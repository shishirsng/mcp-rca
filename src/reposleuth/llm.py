"""The connection to a model, through OpenRouter."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, SecretStr

from reposleuth.settings import Settings, full_model_name

BASE_URL = "https://openrouter.ai/api/v1"


class Usage(BaseModel):
    """What a run has used so far."""

    model_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None  # None as long as OpenRouter has not reported a price
    models: list[str] = []

    def add(self, message: AIMessage) -> Usage:
        tokens: dict[str, Any] = dict(message.usage_metadata or {})
        info = message.response_metadata
        prices, name = info.get("openrouter_cost") or [], info.get("model_name")
        cost = prices[-1] if prices else None
        return Usage(
            model_calls=self.model_calls + 1,
            tool_calls=self.tool_calls,
            input_tokens=self.input_tokens + tokens.get("input_tokens", 0),
            output_tokens=self.output_tokens + tokens.get("output_tokens", 0),
            cost_usd=self.cost_usd if cost is None else (self.cost_usd or 0.0) + float(cost),
            models=[*self.models, name] if name and name not in self.models else self.models,
        )


class OpenRouterChat(ChatOpenAI):
    """ChatOpenAI drops the price that OpenRouter adds to each answer. This keeps it."""

    def _convert_chunk_to_generation_chunk(self, chunk: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        generation = super()._convert_chunk_to_generation_chunk(chunk, *args, **kwargs)
        cost = (chunk.get("usage") or {}).get("cost")
        if generation is not None and cost is not None:
            # A list, because LangChain joins the pieces of an answer and cannot join two plain numbers.
            generation.message.response_metadata["openrouter_cost"] = [cost]
        return generation


def connect(settings: Settings, model: str = "", session: str = "", base_url: str = BASE_URL) -> BaseChatModel:
    """Create the model client. ``session`` asks OpenRouter to stay with one model for the whole run."""
    return OpenRouterChat(
        model=full_model_name(model) if model else settings.model,
        api_key=SecretStr(settings.api_key),
        base_url=base_url,
        temperature=0,
        streaming=True,  # slow models would otherwise run into connection timeouts
        stream_usage=True,
        max_retries=3,
        default_headers={
            "HTTP-Referer": "https://github.com/shishirsng/mcp-rca",
            "X-Title": "RepoSleuth",
            **({"X-Session-Id": session} if session else {}),
        },
    )


def explain(error: Exception) -> str:
    """Say in one sentence what to do about a failed model call."""
    kinds = {kind.__name__ for kind in type(error).__mro__}
    if kinds & {"TimeoutError", "APITimeoutError"}:
        return "The model did not answer in time. Try again, or choose another one with --model."
    status = getattr(error, "status_code", None)
    said = " ".join(str(error).split())[:300]
    known = {
        401: "OpenRouter did not accept the API key. Check OPENROUTER_API_KEY in your .env file.",
        402: "Your OpenRouter credit is used up. Add credit, or use a free model with --model free.",
        403: "OpenRouter refused the request. The model may not be allowed for your account.",
        404: "No provider can serve this model with tools and your privacy settings. Try another --model.",
        429: "Too many requests to this model right now. Wait a minute, or choose another one with --model.",
    }
    if status in known:
        return f"{known[status]} (It said: {said})"
    if "APIConnectionError" in kinds:
        return "OpenRouter could not be reached. Check your internet connection."
    return f"The model call failed ({type(error).__name__}): {said}"
