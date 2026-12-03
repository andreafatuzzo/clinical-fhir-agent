"""Neutral LLM types: what the agent loop sees of any provider (SRS-014; section 4.3.3)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from fhir_agent.llm.settings import ModelSettings

JsonObject = dict[str, Any]


class StopKind(StrEnum):
    TOOL_USE = "tool_use"
    END_TURN = "end_turn"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    CONTEXT_WINDOW = "context_window"
    OTHER = "other"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: JsonObject
    strict: bool = False


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: JsonObject


@dataclass(frozen=True)
class ToolOutcome:
    call_id: str
    text: str
    is_error: bool


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            self.cache_read_input_tokens + other.cache_read_input_tokens,
        )

    def to_json(self) -> JsonObject:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
        }


@dataclass(frozen=True)
class LLMTurn:
    stop: StopKind
    raw_stop_reason: str | None
    text: str
    tool_calls: tuple[ToolCall, ...]
    usage: TokenUsage
    served_model: str | None = None
    request_id: str | None = None


class Conversation(Protocol):
    async def next_turn(self) -> LLMTurn:
        """Next model response; raises ``ProviderError``."""
        ...

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None: ...


class LLMProvider(Protocol):
    @property
    def provider_name(self) -> str: ...

    @property
    def settings(self) -> ModelSettings: ...

    def start(self, system: str, tools: Sequence[ToolSpec], question: str) -> Conversation: ...


class ProviderError(Exception):
    """Provider failure after retries. Carries no free text from the SDK or API (SRS-018)."""

    def __init__(self, error_type: str, status_code: int | None, request_id: str | None) -> None:
        super().__init__(error_type)
        self.error_type = error_type
        self.status_code = status_code
        self.request_id = request_id


class ConfigurationError(Exception):
    """Missing API key or unknown model; the message never contains a credential value."""
