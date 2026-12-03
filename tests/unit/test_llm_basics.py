"""Unit tests: model settings, API key lookup, token usage, ScriptedProvider."""

from __future__ import annotations

import anyio
import pytest

from fhir_agent.llm.anthropic_provider import api_key_from_env
from fhir_agent.llm.fake import ScriptedProvider
from fhir_agent.llm.settings import MODELS
from fhir_agent.llm.types import (
    ConfigurationError,
    LLMTurn,
    ProviderError,
    StopKind,
    TokenUsage,
    ToolOutcome,
    ToolSpec,
)

SETTINGS = MODELS["claude-opus-5-5"]


def turn(text: str = "", usage: TokenUsage | None = None) -> LLMTurn:
    return LLMTurn(StopKind.END_TURN, "end_turn", text, (), usage or TokenUsage())


def test_settings_to_json_is_complete_and_has_no_secret() -> None:
    data = SETTINGS.to_json()
    assert data == {
        "model_id": "claude-opus-5-5",
        "effort": "medium",
        "max_tokens": 16000,
        "max_tool_calls": 12,
        "request_timeout_s": 300.0,
        "max_retries": 2,
        "tool_choice": "auto",
        "strict_tools": ["submit_answer"],
        "prompt_caching": "automatic",
        "base_url": "https://api.anthropic.com",
    }


def test_both_models_pinned_identically() -> None:
    assert set(MODELS) == {"claude-opus-5-5", "claude-haiku-5-5"}
    a, b = MODELS["claude-opus-5-5"], MODELS["claude-haiku-5-5"]
    assert a.to_json() | {"model_id": ""} == b.to_json() | {"model_id": ""}


def test_api_key_from_env() -> None:
    assert api_key_from_env({"ANTHROPIC_API_KEY": "k"}) == "k"
    for env in ({}, {"ANTHROPIC_API_KEY": "  "}, {"ANTHROPIC_AUTH_TOKEN": "x"}):
        with pytest.raises(ConfigurationError) as info:
            api_key_from_env(env)
        assert "ANTHROPIC_API_KEY" in str(info.value)


def test_api_key_default_reads_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    assert api_key_from_env() == "from-env"


def test_usage_add_and_json() -> None:
    total = TokenUsage(1, 2, 3, 4) + TokenUsage(10, 20, 30, 40)
    assert total.to_json() == {
        "input_tokens": 11,
        "output_tokens": 22,
        "cache_creation_input_tokens": 33,
        "cache_read_input_tokens": 44,
    }


def test_provider_error_has_no_free_text() -> None:
    err = ProviderError("APIStatusError", 401, "req_1")
    assert str(err) == "APIStatusError"
    assert (err.status_code, err.request_id) == (401, "req_1")


def test_scripted_provider_steps_and_recording() -> None:
    seen: list[list[ToolOutcome]] = []

    def step(outcomes: list[ToolOutcome]) -> LLMTurn:
        seen.append(list(outcomes))
        return turn("from callable")

    provider = ScriptedProvider(SETTINGS, [[turn("first"), step, ProviderError("E", 500, None)]])
    spec = ToolSpec("t", "d", {})
    conv = provider.start("sys", [spec], "q?")
    out = ToolOutcome("c1", "text", False)

    async def go() -> None:
        assert (await conv.next_turn()).text == "first"
        conv.add_tool_outcomes([out])
        assert (await conv.next_turn()).text == "from callable"
        with pytest.raises(ProviderError):
            await conv.next_turn()
        with pytest.raises(RuntimeError):
            await conv.next_turn()

    anyio.run(go)
    assert seen == [[out]]
    assert provider.provider_name == "scripted"
    assert provider.systems == ["sys"] and provider.questions == ["q?"]
    assert provider.tools == [(spec,)] and provider.outcomes == [[[out]]]


def test_scripted_provider_runs_out_of_scripts() -> None:
    provider = ScriptedProvider(SETTINGS, [[turn()]])
    provider.start("s", [], "q")
    with pytest.raises(RuntimeError):
        provider.start("s", [], "q")
