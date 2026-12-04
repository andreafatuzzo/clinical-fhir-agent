"""Result envelope shared by every tool (SRS-010, SRS-011; architecture.md section 4.2.4).

An empty result is ``status ok, total 0, complete true`` (SRS-011); a failure is an error
result without items (SRS-011); a list cut to the limit says so, with the total (SRS-010).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from fhir_agent.fhir.errors import (
    FhirClientError,
    FhirHttpError,
    FhirResponseError,
    FhirTimeoutError,
    FhirUnavailableError,
    HostNotAllowedError,
    SearchLimitError,
)

JsonObject = dict[str, Any]
_DETAIL_MAX: Final = 500


class ErrorCause(StrEnum):
    """Why a tool call returned no data (SRS-011)."""

    INVALID_ARGUMENT = "invalid_argument"
    PATIENT_NOT_FOUND = "patient_not_found"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    HTTP_ERROR = "http_error"
    INVALID_RESPONSE = "invalid_response"
    HOST_NOT_ALLOWED = "host_not_allowed"
    TOO_MANY_MATCHES = "too_many_matches"
    INTERNAL_ERROR = "internal_error"
    # Produced by the agent's patient guard (SRS-015), never by the MCP server.
    PATIENT_MISMATCH = "patient_mismatch"


@dataclass(frozen=True)
class ToolError:
    """Error part of an error result."""

    cause: ErrorCause
    detail: str
    http_status: int | None = None


# Sort order and the filters that narrow a list, per tool (text of ``message``).
_ORDER: Final = {
    "search_patients": ("reference", ""),
    "get_medications": ("authoredOn, most recent first", "the status filter"),
    "get_observations": (
        "effective date, most recent first",
        "the code, category, date_from and date_to filters",
    ),
    "get_conditions": ("onset date, most recent first", "the clinical_status filter"),
    "get_allergies": ("recordedDate, most recent first", ""),
    "get_encounters": ("period start, most recent first", "the date_from and date_to filters"),
}


@dataclass(frozen=True)
class ToolResult:
    """Envelope returned by every tool."""

    tool: str
    patient_id: str | None
    filters: Mapping[str, str]
    items: tuple[JsonObject, ...]
    total: int | None
    limit: int
    excluded_other_patient: int = 0
    error: ToolError | None = None
    # Replaces the generated message when set (check_interaction, SRS-016).
    notice: str | None = None

    def __post_init__(self) -> None:
        if self.error is not None:
            if self.items or self.total is not None:
                raise ValueError("an error result carries no items and no total")
        else:
            if self.total is None or self.total < len(self.items):
                raise ValueError("total must be >= number of items")
            if len(self.items) > self.limit:
                raise ValueError("items exceed the limit")

    @property
    def status(self) -> str:
        return "ok" if self.error is None else "error"

    @property
    def returned(self) -> int:
        return len(self.items)

    @property
    def complete(self) -> bool:
        return self.status == "ok" and self.total == self.returned

    @property
    def message(self) -> str:
        """One sentence for the model (wording not covered by requirements)."""
        if self.notice is not None:
            return self.notice
        if self.error is not None:
            return (
                f"The call failed ({self.error.cause}); no data was retrieved, so the absence "
                "of data must not be inferred."
            )
        parts: list[str] = []
        if self.total == 0:
            parts.append("No matching resources were found.")
        elif self.complete:
            parts.append(f"Complete: all {self.total} matching resources are listed.")
        else:
            order, narrow = _ORDER.get(self.tool, ("", ""))
            text = (
                f"Incomplete: {self.returned} of {self.total} matching resources are listed"
                f" (sorted by {order})."
            )
            if narrow:
                text += f" Narrow the list with {narrow}, or tell the user the list is partial."
            else:
                text += " Tell the user the list is partial."
            parts.append(text)
        if self.tool == "search_patients" and (self.total or 0) > 1:
            parts.append(
                "Several patients match; none has been chosen: do not pick one, and refuse, "
                "say how many patients match and ask for the patient ID, without listing them."
            )
        if self.excluded_other_patient:
            parts.append(
                f"Warning: {self.excluded_other_patient} resources of other patients were "
                "returned by the server and discarded."
            )
        return " ".join(parts)

    def to_json(self) -> JsonObject:
        return {
            "tool": self.tool,
            "status": self.status,
            "patient_id": self.patient_id,
            "filters": dict(self.filters),
            "total": self.total,
            "returned": self.returned,
            "complete": self.complete,
            "limit": self.limit,
            "excluded_other_patient": self.excluded_other_patient,
            "message": self.message,
            "items": list(self.items),
            "error": None
            if self.error is None
            else {
                "cause": str(self.error.cause),
                "detail": self.error.detail,
                "http_status": self.error.http_status,
            },
        }


def error_from_exception(exc: FhirClientError) -> ToolError:
    """Map a FHIR client failure to an error cause (SRS-011); order as in the design."""
    detail = str(exc)[:_DETAIL_MAX]
    if isinstance(exc, HostNotAllowedError):
        return ToolError(ErrorCause.HOST_NOT_ALLOWED, detail)
    if isinstance(exc, FhirTimeoutError):
        return ToolError(ErrorCause.TIMEOUT, detail)
    if isinstance(exc, FhirUnavailableError):
        return ToolError(ErrorCause.UNAVAILABLE, detail)
    if isinstance(exc, FhirHttpError):
        return ToolError(ErrorCause.HTTP_ERROR, detail, exc.status_code)
    if isinstance(exc, FhirResponseError):
        return ToolError(ErrorCause.INVALID_RESPONSE, detail)
    if isinstance(exc, SearchLimitError):
        return ToolError(ErrorCause.TOO_MANY_MATCHES, detail)
    return ToolError(ErrorCause.INTERNAL_ERROR, detail)


def dumps(result: ToolResult) -> str:
    """Serialize as the single JSON text block sent over MCP."""
    return json.dumps(result.to_json(), ensure_ascii=False, separators=(",", ":"))
