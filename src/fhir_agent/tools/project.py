"""Projection of FHIR resources into tool items (SRS-008, SRS-009; architecture.md 4.2.7).

An item is the source elements copied whole, never mapped, converted or derived.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any, Final

JsonObject = dict[str, Any]

ELEMENTS: Final[dict[str, tuple[str, ...]]] = {
    "Patient": ("name", "gender", "birthDate"),
    "PatientOverview": ("name", "gender", "birthDate", "deceased[x]"),
    "MedicationRequest": (
        "status",
        "intent",
        "category",
        "medication[x]",
        "authoredOn",
        "dosageInstruction",
        "reasonCode",
        "reasonReference",
    ),
    "Observation": (
        "status",
        "category",
        "code",
        "effective[x]",
        "value[x]",
        "dataAbsentReason",
        "interpretation",
        "referenceRange",
        "component",
    ),
    "Condition": (
        "clinicalStatus",
        "verificationStatus",
        "category",
        "code",
        "onset[x]",
        "abatement[x]",
        "recordedDate",
    ),
    "AllergyIntolerance": (
        "clinicalStatus",
        "verificationStatus",
        "type",
        "category",
        "criticality",
        "code",
        "onset[x]",
        "recordedDate",
        "reaction",
    ),
    "Encounter": ("status", "class", "type", "period", "reasonCode", "reasonReference"),
}


def reference_of(resource: JsonObject) -> str:
    """``<resourceType>/<id>`` of the resource as stored on the server (SRS-008)."""
    return f"{resource['resourceType']}/{resource['id']}"


def project(resource: JsonObject, table: str | None = None) -> JsonObject:
    """Project ``resource`` with the element table ``table`` (default: its resourceType)."""
    elements = ELEMENTS[table or str(resource["resourceType"])]
    item: JsonObject = {"reference": reference_of(resource), "id": resource["id"]}
    for element in elements:
        if element.endswith("[x]"):
            prefix = element[:-3]
            for key, value in resource.items():
                if key.startswith(prefix) and len(key) > len(prefix) and key[len(prefix)].isupper():
                    item[key] = copy.deepcopy(value)
        elif element in resource:
            item[element] = copy.deepcopy(resource[element])
    return item


def _get(resource: JsonObject, *path: str) -> Any:
    value: Any = resource
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _first(resource: JsonObject, *paths: tuple[str, ...]) -> Any:
    for path in paths:
        value = _get(resource, *path)
        if value is not None:
            return value
    return None


SORT_SOURCES: Final[dict[str, tuple[tuple[str, ...], ...]]] = {
    "MedicationRequest": (("authoredOn",),),
    "Observation": (("effectiveDateTime",), ("effectivePeriod", "start")),
    "Condition": (("onsetDateTime",), ("recordedDate",)),
    "AllergyIntolerance": (("recordedDate",),),
    "Encounter": (("period", "start"),),
}


def sort_timestamp(resource: JsonObject) -> float | None:
    """Sort key value (UTC epoch seconds) or None when missing or unparseable."""
    raw = _first(resource, *SORT_SOURCES.get(str(resource.get("resourceType")), ()))
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def sort_resources(resources: list[JsonObject], *, by_date: bool) -> list[JsonObject]:
    """Order by date descending (missing last), ties by reference; or by reference only."""
    ordered = sorted(resources, key=reference_of)
    if not by_date:
        return ordered

    def key(resource: JsonObject) -> tuple[int, float]:
        ts = sort_timestamp(resource)
        return (1, 0.0) if ts is None else (0, -ts)

    return sorted(ordered, key=key)  # stable: ties keep reference order
