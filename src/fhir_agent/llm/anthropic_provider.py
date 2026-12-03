"""Claude API provider (SRS-014, SRS-018; architecture.md section 4.3.5).

The only module that imports ``anthropic``. The API key comes only from the environment
variable ``ANTHROPIC_API_KEY`` and is passed explicitly to the SDK client, which disables the
SDK's own credential chain (profiles on disk, other environment variables). SDK exceptions
become ``ProviderError`` without any message text; the key is never logged or recorded.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any, Final

import anthropic
import httpx2

from fhir_agent.llm.settings import BASE_URL, ModelSettings
from fhir_agent.llm.types import (
    ConfigurationError,
    Conversation,
    LLMTurn,
    ProviderError,
    StopKind,
    TokenUsage,
    ToolCall,
    ToolOutcome,
    ToolSpec,
)

ANTHROPIC_BASE_URL: Final = BASE_URL
API_KEY_ENV: Final = "ANTHROPIC_API_KEY"

_STOP_KINDS: Final = {
    "tool_use": StopKind.TOOL_USE,
    "end_turn": StopKind.END_TURN,
    "max_tokens": StopKind.MAX_TOKENS,
    "refusal": StopKind.REFUSAL,
    "model_context_window_exceeded": StopKind.CONTEXT_WINDOW,
}


def api_key_from_env(environ: Mapping[str, str] | None = None) -> str:
    """The API key from ``ANTHROPIC_API_KEY`` only; the error message never holds a value."""
    source = os.environ if environ is None else environ
    key = source.get(API_KEY_ENV, "")
    if not key.strip():
        raise ConfigurationError(f"environment variable {API_KEY_ENV} is not set")
    return key


def _tool_param(spec: ToolSpec) -> dict[str, Any]:
    param: dict[str, Any] = {
        "name": spec.name,
        "description": spec.description,
        "input_schema": spec.input_schema,
    }
    if spec.strict:
        param["strict"] = True
    return param


def _provider_error(exc: anthropic.APIError) -> ProviderError:
    status = getattr(exc, "status_code", None)
    request_id = getattr(exc, "request_id", None)
    return ProviderError(
        type(exc).__name__,
        status if isinstance(status, int) else None,
        request_id if isinstance(request_id, str) else None,
    )


class _AnthropicConversation:
    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        settings: ModelSettings,
        system: str,
        tools: Sequence[ToolSpec],
        question: str,
    ) -> None:
        self._client = client
        self._settings = settings
        self._system = [{"type": "text", "text": system}]
        self._tools = [_tool_param(t) for t in tools]
        self._messages: list[dict[str, Any]] = [{"role": "user", "content": question}]

    async def next_turn(self) -> LLMTurn:
        s = self._settings
        error: ProviderError | None = None
        try:
            request: dict[str, Any] = {
                "model": s.model_id,
                "max_tokens": s.max_tokens,
                "system": self._system,
                "tools": self._tools,
                "tool_choice": {"type": "auto"},
                "output_config": {"effort": s.effort},
                "cache_control": {"type": "ephemeral"},
                "messages": self._messages,
            }
            response = await self._client.messages.create(**request)
        except anthropic.APIError as exc:
            error = _provider_error(exc)
        if error is not None:
            # Raised outside the handler, so the SDK exception (which may carry the API
            # response body) is not even kept as __context__ (SRS-018).
            raise error
        # Appended unchanged: thinking blocks must go back while tool use continues.
        self._messages.append({"role": "assistant", "content": response.content})
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in response.content:
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else {}
                calls.append(ToolCall(block.id, block.name, args))
        usage = response.usage
        raw = response.stop_reason
        return LLMTurn(
            stop=_STOP_KINDS.get(raw or "", StopKind.OTHER),
            raw_stop_reason=raw,
            text="\n".join(texts),
            tool_calls=tuple(calls),
            usage=TokenUsage(
                usage.input_tokens or 0,
                usage.output_tokens or 0,
                usage.cache_creation_input_tokens or 0,
                usage.cache_read_input_tokens or 0,
            ),
            served_model=response.model,
            request_id=getattr(response, "_request_id", None),
        )

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        blocks = [
            {
                "type": "tool_result",
                "tool_use_id": o.call_id,
                "content": o.text,
                "is_error": o.is_error,
            }
            for o in outcomes
        ]
        self._messages.append({"role": "user", "content": blocks})


class AnthropicProvider:
    """Satisfies ``LLMProvider``. The key lives only inside the SDK client."""

    def __init__(
        self,
        settings: ModelSettings,
        *,
        api_key: str,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            base_url=ANTHROPIC_BASE_URL,
            max_retries=settings.max_retries,
            timeout=settings.request_timeout_s,
            open_telemetry=False,
            http_client=http_client,
        )

    @classmethod
    def from_env(cls, settings: ModelSettings) -> AnthropicProvider:
        return cls(settings, api_key=api_key_from_env())

    @property
    def provider_name(self) -> str:
        return "anthropic"

    @property
    def settings(self) -> ModelSettings:
        return self._settings

    def start(self, system: str, tools: Sequence[ToolSpec], question: str) -> Conversation:
        return _AnthropicConversation(self._client, self._settings, system, tools, question)
