"""Run record: one JSON line per run (SRS-017; architecture.md section 4.3.10).

No field holds the API key or any SDK or API error message (SRS-018).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fhir_agent.agent.answer import FinalAnswer
from fhir_agent.llm.types import JsonObject, TokenUsage, ToolSpec

RECORD_VERSION = 3  # SRS-028: answer_check.discarded


def sha256_text(text: str) -> str:
    """SHA-256 of the UTF-8 bytes, lower-case hex."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def spec_to_json(spec: ToolSpec) -> JsonObject:
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": spec.input_schema,
        "strict": spec.strict,
    }


def tools_digest(specs: Sequence[ToolSpec]) -> str:
    """Digest of the tool surface exactly as sent, in order (SRS-017 tool descriptions)."""
    canonical = json.dumps(
        [spec_to_json(s) for s in specs],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return sha256_text(canonical)


@dataclass(frozen=True)
class TurnRecord:
    index: int
    stop_reason: str
    text: str
    served_model: str | None
    request_id: str | None
    usage: TokenUsage

    def to_json(self) -> JsonObject:
        return {
            "index": self.index,
            "stop_reason": self.stop_reason,
            "text": self.text,
            "served_model": self.served_model,
            "request_id": self.request_id,
            "usage": self.usage.to_json(),
        }


@dataclass(frozen=True)
class ToolCallRecord:
    index: int
    turn: int
    call_id: str
    name: str
    arguments: JsonObject
    sent: bool
    blocked: str | None
    is_error: bool
    status: str | None
    total: int | None
    complete: bool | None
    result_sha256: str
    result_chars: int
    references: tuple[str, ...]
    duration_s: float

    def to_json(self) -> JsonObject:
        return {
            "index": self.index,
            "turn": self.turn,
            "call_id": self.call_id,
            "name": self.name,
            "arguments": self.arguments,
            "sent": self.sent,
            "blocked": self.blocked,
            "is_error": self.is_error,
            "status": self.status,
            "total": self.total,
            "complete": self.complete,
            "result_sha256": self.result_sha256,
            "result_chars": self.result_chars,
            "references": list(self.references),
            "duration_s": self.duration_s,
        }


@dataclass(frozen=True)
class ProviderErrorRecord:
    error_type: str
    status_code: int | None
    request_id: str | None

    def to_json(self) -> JsonObject:
        return {
            "error_type": self.error_type,
            "status_code": self.status_code,
            "request_id": self.request_id,
        }


@dataclass(frozen=True)
class AnswerCheckRecord:
    accepted: bool
    ungrounded: tuple[str, ...]
    detail: str
    discarded: tuple[str, ...] = ()  # SRS-028

    def to_json(self) -> JsonObject:
        return {
            "accepted": self.accepted,
            "ungrounded": list(self.ungrounded),
            "detail": self.detail,
            "discarded": list(self.discarded),
        }


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    software_version: str
    started_at: str
    duration_s: float
    question: str
    reference_date: str | None
    provider: str
    settings: JsonObject
    system_prompt_sha256: str
    tools_sha256: str
    interaction_table_sha256: str
    tool_names: tuple[str, ...]
    mcp_transport: str
    fhir_base_url: str | None
    turns: tuple[TurnRecord, ...]
    tool_calls: tuple[ToolCallRecord, ...]
    bound_patient_id: str | None
    retrieved_references: tuple[str, ...]
    raw_answer: Any
    answer_check: AnswerCheckRecord | None
    accepted_answer: FinalAnswer
    provider_error: ProviderErrorRecord | None
    usage_total: TokenUsage
    record_version: int = RECORD_VERSION

    def to_json(self) -> JsonObject:
        return {
            "record_version": self.record_version,
            "run_id": self.run_id,
            "software_version": self.software_version,
            "started_at": self.started_at,
            "duration_s": self.duration_s,
            "question": self.question,
            "reference_date": self.reference_date,
            "model": {"provider": self.provider, "settings": self.settings},
            "digests": {
                "system_prompt_sha256": self.system_prompt_sha256,
                "tools_sha256": self.tools_sha256,
                "interaction_table_sha256": self.interaction_table_sha256,
            },
            "tool_names": list(self.tool_names),
            "mcp_transport": self.mcp_transport,
            "fhir_base_url": self.fhir_base_url,
            "turns": [t.to_json() for t in self.turns],
            "tool_calls": [c.to_json() for c in self.tool_calls],
            "bound_patient_id": self.bound_patient_id,
            "retrieved_references": list(self.retrieved_references),
            "raw_answer": self.raw_answer,
            "answer_check": None if self.answer_check is None else self.answer_check.to_json(),
            "accepted_answer": self.accepted_answer.to_json(),
            "provider_error": None
            if self.provider_error is None
            else self.provider_error.to_json(),
            "usage_total": self.usage_total.to_json(),
        }


def append_record(path: Path, record: RunRecord) -> None:
    """Append one JSON line (UTF-8), creating the parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record.to_json(), ensure_ascii=False, separators=(",", ":"))
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
