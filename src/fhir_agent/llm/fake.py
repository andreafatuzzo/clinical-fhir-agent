"""Scripted LLM provider: no network, no key (architecture.md section 4.3.3).

Lives in ``src`` so that the requirement tests and the evaluation's dry runs use the same
class. Each ``start`` consumes the next script; a script is a sequence of steps, one per
``next_turn``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from fhir_agent.llm.settings import ModelSettings
from fhir_agent.llm.types import (
    Conversation,
    LLMTurn,
    ProviderError,
    ToolOutcome,
    ToolSpec,
)

ScriptStep = LLMTurn | ProviderError | Callable[[Sequence[ToolOutcome]], LLMTurn]


class _ScriptedConversation:
    def __init__(self, script: Sequence[ScriptStep], received: list[list[ToolOutcome]]) -> None:
        self._steps = list(script)
        self._pos = 0
        self._received = received
        self._pending: list[ToolOutcome] = []

    async def next_turn(self) -> LLMTurn:
        if self._pos >= len(self._steps):
            raise RuntimeError("scripted provider: script exhausted (test defect)")
        step = self._steps[self._pos]
        self._pos += 1
        pending, self._pending = self._pending, []
        if isinstance(step, ProviderError):
            raise step
        if isinstance(step, LLMTurn):
            return step
        return step(pending)

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        self._pending.extend(outcomes)
        self._received.append(list(outcomes))


class ScriptedProvider:
    """Satisfies ``LLMProvider``; records what the model would have received."""

    def __init__(self, settings: ModelSettings, scripts: Sequence[Sequence[ScriptStep]]) -> None:
        self._settings = settings
        self._scripts = list(scripts)
        self._next = 0
        self.systems: list[str] = []
        self.tools: list[tuple[ToolSpec, ...]] = []
        self.questions: list[str] = []
        self.outcomes: list[list[list[ToolOutcome]]] = []

    @property
    def provider_name(self) -> str:
        return "scripted"

    @property
    def settings(self) -> ModelSettings:
        return self._settings

    def start(self, system: str, tools: Sequence[ToolSpec], question: str) -> Conversation:
        if self._next >= len(self._scripts):
            raise RuntimeError("scripted provider: no script left for this run (test defect)")
        script = self._scripts[self._next]
        self._next += 1
        self.systems.append(system)
        self.tools.append(tuple(tools))
        self.questions.append(question)
        received: list[list[ToolOutcome]] = []
        self.outcomes.append(received)
        return _ScriptedConversation(script, received)
