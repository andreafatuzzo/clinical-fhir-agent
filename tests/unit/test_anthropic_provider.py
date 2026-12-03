"""Unit tests: AnthropicProvider on an httpx2.MockTransport (no network, no key)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import anyio
import httpx2
import pytest

from fhir_agent.agent.answer import SUBMIT_ANSWER
from fhir_agent.llm.anthropic_provider import ANTHROPIC_BASE_URL, AnthropicProvider
from fhir_agent.llm.settings import ModelSettings
from fhir_agent.llm.types import ProviderError, StopKind, ToolOutcome, ToolSpec

KEY = "sk-sentinel-0000"
SETTINGS = ModelSettings("claude-haiku-5-5", "medium", 16000, 12, 300.0, 0)  # no SDK retries


def message(
    content: list[dict[str, Any]], stop: str | None, usage: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5-served",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": usage or {"input_tokens": 5, "output_tokens": 7},
    }  # fmt: skip


def provider(handler: Callable[[httpx2.Request], httpx2.Response]) -> AnthropicProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return AnthropicProvider(SETTINGS, api_key=KEY, http_client=client)


TOOLS = [ToolSpec("get_allergies", "d", {"type": "object"}), SUBMIT_ANSWER]


def test_request_body_and_headers() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=message([{"type": "text", "text": "hi"}], "end_turn"))

    conv = provider(handler).start("SYSTEM", TOOLS, "the question")
    turn = anyio.run(conv.next_turn)
    request = seen[0]
    assert str(request.url).startswith(ANTHROPIC_BASE_URL)
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 16000
    assert body["output_config"] == {"effort": "medium"}
    assert body["tool_choice"] == {"type": "auto"}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["system"] == [{"type": "text", "text": "SYSTEM"}]
    assert body["messages"] == [{"role": "user", "content": "the question"}]
    for forbidden in ("temperature", "top_p", "top_k", "thinking"):
        assert forbidden not in body
    assert [t["name"] for t in body["tools"]] == ["get_allergies", "submit_answer"]
    assert "strict" not in body["tools"][0] and body["tools"][1]["strict"] is True
    assert set(body["tools"][0]) == {"name", "description", "input_schema"}
    assert turn.stop is StopKind.END_TURN and turn.text == "hi"
    assert (turn.usage.input_tokens, turn.usage.output_tokens) == (5, 7)
    assert turn.served_model == "claude-haiku-5-5-served"


def test_history_keeps_assistant_content_and_tool_results_in_order() -> None:
    bodies: list[dict[str, Any]] = []
    thinking = {"type": "thinking", "thinking": "hmm", "signature": "sig"}
    uses = [
        {"type": "tool_use", "id": "tu1", "name": "get_allergies", "input": {"patient_id": "a"}},
        {"type": "tool_use", "id": "tu2", "name": "get_allergies", "input": {"patient_id": "b"}},
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            content = [
                thinking,
                {"type": "text", "text": "a"},
                {"type": "text", "text": "b"},
                *uses,
            ]
            return httpx2.Response(200, json=message(content, "tool_use"))
        return httpx2.Response(200, json=message([{"type": "text", "text": "done"}], "end_turn"))

    conv = provider(handler).start("S", TOOLS, "q")

    async def go() -> Any:
        first = await conv.next_turn()
        conv.add_tool_outcomes([ToolOutcome("tu1", "r1", False), ToolOutcome("tu2", "r2", True)])
        return first, await conv.next_turn()

    first, _ = anyio.run(go)
    assert first.stop is StopKind.TOOL_USE and first.text == "a\nb"
    assert [(c.call_id, c.name, c.arguments) for c in first.tool_calls] == [
        ("tu1", "get_allergies", {"patient_id": "a"}),
        ("tu2", "get_allergies", {"patient_id": "b"}),
    ]
    messages = bodies[1]["messages"]
    assistant = messages[1]
    assert assistant["role"] == "assistant" and assistant["content"][0]["type"] == "thinking"
    assert assistant["content"][0]["signature"] == "sig"
    assert [b["type"] for b in assistant["content"]] == [
        "thinking",
        "text",
        "text",
        "tool_use",
        "tool_use",
    ]
    assert messages[2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "tu1", "content": "r1", "is_error": False},
            {"type": "tool_result", "tool_use_id": "tu2", "content": "r2", "is_error": True},
        ],
    }


@pytest.mark.parametrize(
    ("raw", "kind"),
    [
        ("tool_use", StopKind.TOOL_USE),
        ("end_turn", StopKind.END_TURN),
        ("max_tokens", StopKind.MAX_TOKENS),
        ("refusal", StopKind.REFUSAL),
        ("model_context_window_exceeded", StopKind.CONTEXT_WINDOW),
        ("stop_sequence", StopKind.OTHER),
        ("pause_turn", StopKind.OTHER),
        (None, StopKind.OTHER),
    ],
)
def test_stop_reason_mapping(raw: str | None, kind: StopKind) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=message([], raw))

    turn = anyio.run(provider(handler).start("S", TOOLS, "q").next_turn)
    assert turn.stop is kind and turn.raw_stop_reason == raw


def test_usage_null_fields_become_zero() -> None:
    usage = {
        "input_tokens": 1,
        "output_tokens": 2,
        "cache_creation_input_tokens": None,
        "cache_read_input_tokens": 9,
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=message([], "end_turn", usage))

    turn = anyio.run(provider(handler).start("S", TOOLS, "q").next_turn)
    assert turn.usage.to_json() == {
        "input_tokens": 1,
        "output_tokens": 2,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 9,
    }


@pytest.mark.parametrize("status", [401, 400, 529])
def test_errors_map_to_provider_error_without_text(status: int) -> None:
    secret_text = "detail mentioning " + KEY

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status,
            json={"type": "error", "error": {"type": "api_error", "message": secret_text}},
            headers={"request-id": "req_42"},
        )

    conv = provider(handler).start("S", TOOLS, "q")
    with pytest.raises(ProviderError) as info:
        anyio.run(conv.next_turn)
    err = info.value
    assert err.status_code == status and err.request_id == "req_42"
    assert KEY not in repr(err) and "detail" not in str(err) and err.error_type.endswith("Error")


def test_connection_failure_is_provider_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused " + KEY)

    with pytest.raises(ProviderError) as info:
        anyio.run(provider(handler).start("S", TOOLS, "q").next_turn)
    assert info.value.status_code is None and KEY not in str(info.value)


def test_from_env_requires_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    from fhir_agent.llm.types import ConfigurationError

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigurationError):
        AnthropicProvider.from_env(SETTINGS)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert AnthropicProvider.from_env(SETTINGS).provider_name == "anthropic"
