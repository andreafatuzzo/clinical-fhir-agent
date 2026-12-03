"""Pinned model settings (SRS-017; architecture.md section 4.3.4).

Changing any value changes ``to_json()``, which is in every run record and in soup.md:
evaluation reports made with other settings are then not comparable.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

Effort = Literal["low", "medium", "high", "xhigh", "max"]

BASE_URL: Final = "https://api.anthropic.com"


@dataclass(frozen=True)
class ModelSettings:
    """Settings that affect the output of a model; never holds a credential (SRS-018)."""

    model_id: str
    effort: Effort
    max_tokens: int
    max_tool_calls: int
    request_timeout_s: float
    max_retries: int

    def to_json(self) -> dict[str, Any]:
        """These fields plus the fixed request choices of section 4.3.4."""
        return {
            "model_id": self.model_id,
            "effort": self.effort,
            "max_tokens": self.max_tokens,
            "max_tool_calls": self.max_tool_calls,
            "request_timeout_s": self.request_timeout_s,
            "max_retries": self.max_retries,
            "tool_choice": "auto",
            "strict_tools": ["submit_answer"],
            "prompt_caching": "automatic",
            "base_url": BASE_URL,
        }


# One agent model (owner decision 2026-12-03, OP-002 amended); a comparison with a larger model
# is deferred to a phase after the project is complete (OP-016).
MODELS: Final[Mapping[str, ModelSettings]] = {
    "claude-haiku-5-5": ModelSettings("claude-haiku-5-5", "medium", 16_000, 12, 300.0, 2),
}
