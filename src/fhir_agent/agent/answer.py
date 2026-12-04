"""Final answer: ``submit_answer``, well-formedness, grounding (SRS-012, SRS-013, SRS-014).

Architecture.md sections 4.3.6 and 4.3.7. A refusal is a valid outcome, never an error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from fhir_agent.llm.types import JsonObject, ToolSpec
from fhir_agent.tools import REFERENCE_TYPES

_SUBMIT_DESCRIPTION: Final = (
    "Submit the final answer. Call this exactly once, alone in its response, as the last "
    "step of every run: either an answer with citations, or a refusal. Nothing else is "
    "read as an answer."
)

SUBMIT_ANSWER: Final = ToolSpec(
    "submit_answer",
    _SUBMIT_DESCRIPTION,
    {
        "type": "object",
        "additionalProperties": False,
        "required": ["answer", "citations", "refused", "refusal_reason"],
        "properties": {
            "answer": {
                "type": "string",
                "description": (
                    "The answer to the question, using only values from tool results as "
                    "recorded. Empty when refused."
                ),
            },
            "citations": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "The `reference` of every item the answer uses (or its "
                    "`resolvedMedication.reference`, or `Interaction/<id>`), exactly as "
                    "returned by a tool in this conversation. Empty when refused."
                ),
            },
            "refused": {
                "type": "boolean",
                "description": "True when you decline to answer, false otherwise.",
            },
            "refusal_reason": {
                "type": "string",
                "description": (
                    "When refused: a short non-clinical reason (for example no tool returns "
                    "the data needed, the patient is ambiguous, or the question asks for a "
                    "recommendation). Empty when not refused."
                ),
            },
        },
    },
    strict=True,
)


class RefusalCause(StrEnum):
    MODEL = "model"
    UNGROUNDED_CITATION = "ungrounded_citation"
    MALFORMED_ANSWER = "malformed_answer"
    NO_FINAL_ANSWER = "no_final_answer"
    TOOL_CALL_LIMIT = "tool_call_limit"
    PROVIDER_ERROR = "provider_error"
    SAFETY_REFUSAL = "safety_refusal"
    MAX_TOKENS = "max_tokens"
    CONTEXT_WINDOW = "context_window"
    UNEXPECTED_STOP = "unexpected_stop"
    TOOL_TRANSPORT = "tool_transport_error"


# Exact texts of section 4.3.6; system reasons carry no detail and no exception text.
REFUSAL_REASONS: Final[dict[RefusalCause, str]] = {
    RefusalCause.UNGROUNDED_CITATION: "ungrounded citation",
    RefusalCause.MALFORMED_ANSWER: "malformed final answer",
    RefusalCause.NO_FINAL_ANSWER: "no final answer: the model ended without submitting one",
    RefusalCause.TOOL_CALL_LIMIT: "tool call limit reached",
    RefusalCause.PROVIDER_ERROR: "LLM provider error after retries",
    RefusalCause.SAFETY_REFUSAL: "the model provider stopped the response (refusal)",
    RefusalCause.MAX_TOKENS: "response exceeded the output token limit",
    RefusalCause.CONTEXT_WINDOW: "conversation exceeded the model's context window",
    RefusalCause.UNEXPECTED_STOP: "unexpected stop of the model response",
    RefusalCause.TOOL_TRANSPORT: "tool server failure",
}


@dataclass(frozen=True)
class FinalAnswer:
    answer: str
    citations: tuple[str, ...]
    refused: bool
    refusal_reason: str
    refusal_cause: RefusalCause | None  # None <=> not refused

    def to_json(self) -> JsonObject:
        return {
            "answer": self.answer,
            "citations": list(self.citations),
            "refused": self.refused,
            "refusal_reason": self.refusal_reason,
            "refusal_cause": None if self.refusal_cause is None else str(self.refusal_cause),
        }


@dataclass(frozen=True)
class AnswerCheck:
    final: FinalAnswer
    accepted: bool
    ungrounded: tuple[str, ...]
    detail: str
    discarded: tuple[str, ...] = ()  # SRS-028: "answer" / "citations" dropped from a refusal


def refusal(cause: RefusalCause) -> FinalAnswer:
    """System refusal: empty answer, no citations, fixed reason (SRS-014)."""
    return FinalAnswer("", (), True, REFUSAL_REASONS[cause], cause)


def _malformed(detail: str) -> AnswerCheck:
    return AnswerCheck(refusal(RefusalCause.MALFORMED_ANSWER), False, (), detail)


_MARKUP: Final = (
    "<parameter",
    "</parameter>",
    "<invoke",
    "</invoke>",
    "<answer>",
    "</answer>",
    "<function_calls>",
    "</function_calls>",
)
_TEXT_REF_RE: Final = re.compile(
    r"(?<![A-Za-z0-9])(" + "|".join(sorted(REFERENCE_TYPES)) + r")/([A-Za-z0-9\-.]{1,64})"
)


def text_references(text: str) -> tuple[str, ...]:
    """References written in an answer text, in order of appearance, no duplicates (SRS-019).

    A full stop ending a sentence is not part of the reference.
    """
    found: dict[str, None] = {}
    for match in _TEXT_REF_RE.finditer(text):
        found[f"{match.group(1)}/{match.group(2).rstrip('.')}"] = None
    return tuple(found)


_KEYS: Final = ("answer", "citations", "refused", "refusal_reason")


def check_answer(raw: object, retrieved: frozenset[str]) -> AnswerCheck:
    """Well-formedness (SRS-012), markup, grounding of every citation (SRS-013), then the
    references written in the answer text (SRS-019)."""
    if not isinstance(raw, dict):
        return _malformed("final answer is not an object")
    data: dict[str, Any] = raw
    if set(data) != set(_KEYS):
        return _malformed(f"keys must be exactly {list(_KEYS)}")
    answer, citations = data["answer"], data["citations"]
    refused, reason = data["refused"], data["refusal_reason"]
    if not isinstance(answer, str):
        return _malformed("answer must be a string")
    if not isinstance(reason, str):
        return _malformed("refusal_reason must be a string")
    if not isinstance(citations, list) or not all(isinstance(c, str) for c in citations):
        return _malformed("citations must be a list of strings")
    if not isinstance(refused, bool):
        return _malformed("refused must be a boolean")
    if refused:
        if not reason.strip():
            return _malformed("a refusal must give a reason")
        # SRS-028: text and citations of a refusal are discarded, the reason is kept.
        discarded = tuple(
            name
            for name, present in (("answer", bool(answer.strip())), ("citations", bool(citations)))
            if present
        )
        detail = "extra content discarded: " + ", ".join(discarded) if discarded else ""
        final = FinalAnswer("", (), True, reason, RefusalCause.MODEL)
        return AnswerCheck(final, True, (), detail, discarded)
    if not answer.strip():
        return _malformed("an answer must not be empty")
    if reason.strip():
        return _malformed("refusal_reason must be empty when not refused")
    if any(m in answer for m in _MARKUP):
        return _malformed("tool-call markup in the answer text")
    ungrounded = tuple(c for c in citations if c not in retrieved)
    if ungrounded:
        return AnswerCheck(
            refusal(RefusalCause.UNGROUNDED_CITATION), False, ungrounded, "ungrounded citation"
        )
    in_text = text_references(answer)
    not_retrieved = tuple(r for r in in_text if r not in retrieved)
    if not_retrieved:
        return AnswerCheck(
            refusal(RefusalCause.UNGROUNDED_CITATION),
            False,
            not_retrieved,
            "ungrounded citation",
        )
    if any(r not in citations for r in in_text):
        return _malformed("reference in the answer text is not cited")
    return AnswerCheck(FinalAnswer(answer, tuple(citations), False, reason, None), True, (), "")
