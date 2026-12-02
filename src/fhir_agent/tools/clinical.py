"""The seven read-only tool functions (SRS-005 to SRS-011; architecture.md 4.2.6-4.2.7).

Each function takes a ``FhirReader`` (GET-only, SRS-005) and returns a ``ToolResult``;
expected failures are returned as error results (SRS-011), never raised. The patient is
checked on every resource (SRS-006); every item carries its FHIR reference (SRS-008).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from datetime import date
from typing import Final

from fhir_agent.fhir.client import FhirReader, SearchResult
from fhir_agent.fhir.errors import FhirClientError, FhirResponseError
from fhir_agent.tools.project import (
    JsonObject,
    project,
    reference_of,
    sort_resources,
)
from fhir_agent.tools.result import ErrorCause, ToolError, ToolResult, error_from_exception
from fhir_agent.tools.scope import InvalidArgumentError, belongs_to, validate_patient_id

_log = logging.getLogger("fhir_agent.tools")

LIST_LIMIT: Final = 50
MEDICATION_STATUSES: Final = (
    "active",
    "on-hold",
    "cancelled",
    "completed",
    "entered-in-error",
    "stopped",
    "draft",
    "unknown",
)
CONDITION_STATUSES: Final = ("active", "recurrence", "relapse", "inactive", "remission", "resolved")
OBSERVATION_CATEGORIES: Final = (
    "social-history",
    "vital-signs",
    "imaging",
    "laboratory",
    "procedure",
    "survey",
    "exam",
    "therapy",
    "activity",
)
_CODE_RE: Final = re.compile(r"^([^|,\s]+\|)?[^|,\s]+$")
_DATE_RE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MED_REF_RE: Final = re.compile(r"^Medication/([A-Za-z0-9\-.]{1,64})$")


# ---- validation -------------------------------------------------------------------------


def _check_date(name: str, value: str) -> str:
    if not _DATE_RE.fullmatch(value):
        raise InvalidArgumentError(f"{name} must be a date YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidArgumentError(f"{name} is not a real calendar date") from exc
    return value


def _check_choice(name: str, value: str, allowed: Sequence[str]) -> str:
    if value not in allowed:
        raise InvalidArgumentError(f"{name} must be one of: {', '.join(allowed)}")
    return value


def _date_filters(
    date_from: str | None, date_to: str | None
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    filters: dict[str, str] = {}
    params: list[tuple[str, str]] = []
    if date_from is not None:
        filters["date_from"] = _check_date("date_from", date_from)
        params.append(("date", f"ge{date_from}"))
    if date_to is not None:
        filters["date_to"] = _check_date("date_to", date_to)
        params.append(("date", f"le{date_to}"))
    if date_from is not None and date_to is not None and date_from > date_to:
        raise InvalidArgumentError("date_from must not be after date_to")
    return filters, params


# ---- common flow ------------------------------------------------------------------------


def _error(
    tool: str, patient_id: str | None, filters: dict[str, str], limit: int, error: ToolError
) -> ToolResult:
    return ToolResult(tool, patient_id, filters, (), None, limit, error=error)


def _check_types(result: SearchResult) -> None:
    for resource in result.matches:
        if resource.get("resourceType") != result.resource_type:
            raise FhirResponseError(
                result.resource_type, f"unexpected resource type {resource.get('resourceType')!r}"
            )
    refs = [reference_of(r) for r in result.matches]
    if len(set(refs)) != len(refs):
        raise FhirResponseError(result.resource_type, "duplicate resource in search result")


def _scope(matches: Sequence[JsonObject], patient_id: str) -> tuple[list[JsonObject], int]:
    """Keep resources of the patient; drop and count the others (SRS-006)."""
    kept: list[JsonObject] = []
    dropped = 0
    for resource in matches:
        if belongs_to(resource, patient_id):
            kept.append(resource)
        else:
            dropped += 1
            _log.warning(
                "dropped resource of another patient: %s/%s",
                resource.get("resourceType"),
                resource.get("id"),
            )
    return kept, dropped


def _fetch_patient(reader: FhirReader, patient_id: str) -> tuple[list[JsonObject], int]:
    result = reader.search("Patient", [("_id", patient_id)])
    _check_types(result)
    kept, dropped = _scope(result.matches, patient_id)
    if not kept:
        raise _PatientNotFoundError(patient_id)
    return kept, dropped


class _PatientNotFoundError(Exception):
    def __init__(self, patient_id: str) -> None:
        super().__init__(f"no Patient with id '{patient_id}' on the server")


def _run(
    tool: str,
    patient_id: object,
    limit: int,
    body: Callable[[str, dict[str, str]], ToolResult],
    validate: Callable[[dict[str, str]], list[tuple[str, str]]] | None = None,
) -> ToolResult:
    """Validate arguments (before any request), run ``body``, map failures (SRS-011)."""
    filters: dict[str, str] = {}
    pid: str | None = None
    try:
        pid = validate_patient_id(patient_id)
        if validate is not None:
            validate(filters)
        return body(pid, filters)
    except InvalidArgumentError as exc:
        return _error(tool, pid, {}, limit, ToolError(ErrorCause.INVALID_ARGUMENT, str(exc)))
    except _PatientNotFoundError as exc:
        return _error(tool, pid, filters, limit, ToolError(ErrorCause.PATIENT_NOT_FOUND, str(exc)))
    except FhirClientError as exc:
        return _error(tool, pid, filters, limit, error_from_exception(exc))


def _list_tool(
    reader: FhirReader,
    tool: str,
    resource_type: str,
    patient_id: str,
    filters: dict[str, str],
    params: list[tuple[str, str]],
    *,
    include: bool = False,
) -> ToolResult:
    _fetch_patient(reader, patient_id)  # existence check (SRS-006)
    query = [("patient", f"Patient/{patient_id}"), *params]
    if include:
        query.append(("_include", "MedicationRequest:medication"))
    found = reader.search(resource_type, query)
    _check_types(found)
    kept, dropped = _scope(found.matches, patient_id)
    ordered = sort_resources(kept, by_date=True)[:LIST_LIMIT]
    items = [project(r) for r in ordered]
    if include:
        _resolve_medications(ordered, items, found.included)
    return ToolResult(tool, patient_id, filters, tuple(items), len(kept), LIST_LIMIT, dropped)


def _resolve_medications(
    resources: Sequence[JsonObject], items: list[JsonObject], included: Sequence[JsonObject]
) -> None:
    """Attach ``resolvedMedication`` from the included Medication (SRS-009; fail closed)."""
    meds = {str(m.get("id")): m for m in included if m.get("resourceType") == "Medication"}
    for resource, item in zip(resources, items, strict=True):
        ref = resource.get("medicationReference")
        if ref is None:
            continue
        text = ref.get("reference") if isinstance(ref, dict) else None
        match = _MED_REF_RE.fullmatch(text) if isinstance(text, str) else None
        if match is None or match.group(1) not in meds:
            raise FhirResponseError("MedicationRequest", f"medication not resolvable: {text!r}")
        item["resolvedMedication"] = {
            "reference": f"Medication/{match.group(1)}",
            "code": meds[match.group(1)].get("code"),
        }


# ---- tools ------------------------------------------------------------------------------


def search_patients(
    reader: FhirReader, name: str | None = None, birth_date: str | None = None
) -> ToolResult:
    """SRS-007: find patients by name and/or birth date; never chooses among matches."""
    tool = "search_patients"
    filters: dict[str, str] = {}
    try:
        params: list[tuple[str, str]] = []
        if name is None and birth_date is None:
            raise InvalidArgumentError("give name or birth_date (at least one)")
        if name is not None:
            words = name.split()
            if not words or len(name) > 100 or len(words) > 4:
                raise InvalidArgumentError("name must have 1 to 4 words and at most 100 characters")
            filters["name"] = " ".join(words)
            params.extend(("name", w) for w in words)
        if birth_date is not None:
            filters["birth_date"] = _check_date("birth_date", birth_date)
            params.append(("birthdate", birth_date))
        found = reader.search("Patient", params)
        _check_types(found)
        ordered = sort_resources(list(found.matches), by_date=False)
        items = tuple(project(r) for r in ordered[:LIST_LIMIT])
        return ToolResult(tool, None, filters, items, len(ordered), LIST_LIMIT)
    except InvalidArgumentError as exc:
        return _error(tool, None, {}, LIST_LIMIT, ToolError(ErrorCause.INVALID_ARGUMENT, str(exc)))
    except FhirClientError as exc:
        return _error(tool, None, filters, LIST_LIMIT, error_from_exception(exc))


def get_patient_overview(reader: FhirReader, patient_id: str) -> ToolResult:
    """SRS-008, SRS-009: demographics of one patient (the Patient resource only)."""
    tool = "get_patient_overview"

    def body(pid: str, filters: dict[str, str]) -> ToolResult:
        kept, dropped = _fetch_patient(reader, pid)
        return ToolResult(tool, pid, filters, (project(kept[0], "PatientOverview"),), 1, 1, dropped)

    return _run(tool, patient_id, 1, body)


def get_medications(reader: FhirReader, patient_id: str, status: str | None = None) -> ToolResult:
    """SRS-008, SRS-009: MedicationRequests of one patient with the resolved Medication."""
    tool = "get_medications"

    params: list[tuple[str, str]] = []

    def validate(filters: dict[str, str]) -> list[tuple[str, str]]:
        if status is not None:
            filters["status"] = _check_choice("status", status, MEDICATION_STATUSES)
            params.append(("status", status))
        return params

    def body(pid: str, filters: dict[str, str]) -> ToolResult:
        return _list_tool(reader, tool, "MedicationRequest", pid, filters, params, include=True)

    return _run(tool, patient_id, LIST_LIMIT, body, validate)


def get_observations(
    reader: FhirReader,
    patient_id: str,
    code: str | None = None,
    category: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> ToolResult:
    """SRS-008, SRS-009: Observations of one patient, optionally filtered."""
    tool = "get_observations"
    params: list[tuple[str, str]] = []

    def validate(filters: dict[str, str]) -> list[tuple[str, str]]:
        if code is not None:
            if len(code) > 200 or not _CODE_RE.fullmatch(code):
                raise InvalidArgumentError("code must be a code or 'system|code'")
            filters["code"] = code
            params.append(("code", code))
        if category is not None:
            filters["category"] = _check_choice("category", category, OBSERVATION_CATEGORIES)
            params.append(("category", category))
        date_filters, date_params = _date_filters(date_from, date_to)
        filters.update(date_filters)
        params.extend(date_params)
        return params

    def body(pid: str, filters: dict[str, str]) -> ToolResult:
        return _list_tool(reader, tool, "Observation", pid, filters, params)

    return _run(tool, patient_id, LIST_LIMIT, body, validate)


def get_conditions(
    reader: FhirReader, patient_id: str, clinical_status: str | None = None
) -> ToolResult:
    """SRS-008, SRS-009: Conditions of one patient, optionally by clinical status."""
    tool = "get_conditions"
    params: list[tuple[str, str]] = []

    def validate(filters: dict[str, str]) -> list[tuple[str, str]]:
        if clinical_status is not None:
            filters["clinical_status"] = _check_choice(
                "clinical_status", clinical_status, CONDITION_STATUSES
            )
            params.append(("clinical-status", clinical_status))
        return params

    def body(pid: str, filters: dict[str, str]) -> ToolResult:
        return _list_tool(reader, tool, "Condition", pid, filters, params)

    return _run(tool, patient_id, LIST_LIMIT, body, validate)


def get_allergies(reader: FhirReader, patient_id: str) -> ToolResult:
    """SRS-008, SRS-009: AllergyIntolerances of one patient."""
    tool = "get_allergies"

    def body(pid: str, filters: dict[str, str]) -> ToolResult:
        return _list_tool(reader, tool, "AllergyIntolerance", pid, filters, [])

    return _run(tool, patient_id, LIST_LIMIT, body)


def get_encounters(
    reader: FhirReader,
    patient_id: str,
    date_from: str | None = None,
    date_to: str | None = None,
) -> ToolResult:
    """SRS-008, SRS-009: Encounters of one patient, optionally in a date range."""
    tool = "get_encounters"
    params: list[tuple[str, str]] = []

    def validate(filters: dict[str, str]) -> list[tuple[str, str]]:
        date_filters, date_params = _date_filters(date_from, date_to)
        filters.update(date_filters)
        params.extend(date_params)
        return params

    def body(pid: str, filters: dict[str, str]) -> ToolResult:
        return _list_tool(reader, tool, "Encounter", pid, filters, params)

    return _run(tool, patient_id, LIST_LIMIT, body, validate)
