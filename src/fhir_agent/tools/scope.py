"""Patient scoping (SRS-006; architecture.md section 4.2.5)."""

from __future__ import annotations

import re
from typing import Any, Final

_ID_RE: Final = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")

# Element holding the patient reference, per resource type (SRS-006).
_PATIENT_ELEMENT: Final = {
    "MedicationRequest": "subject",
    "Observation": "subject",
    "Condition": "subject",
    "Encounter": "subject",
    "AllergyIntolerance": "patient",
}


class InvalidArgumentError(ValueError):
    """A tool argument failed validation; no request was made."""


def validate_patient_id(raw: object) -> str:
    """Strip one leading ``Patient/`` and check the FHIR id pattern (SRS-006)."""
    if not isinstance(raw, str):
        raise InvalidArgumentError("patient_id must be a string")
    value = raw.removeprefix("Patient/")
    if not _ID_RE.fullmatch(value):
        raise InvalidArgumentError(
            "patient_id must be a FHIR id (letters, digits, '-', '.'; at most 64 characters)"
        )
    return value


def belongs_to(resource: dict[str, Any], patient_id: str) -> bool:
    """True only when the resource's patient reference is exactly ``Patient/<id>`` (fail closed)."""
    rtype = resource.get("resourceType")
    if rtype == "Patient":
        return resource.get("id") == patient_id
    element = _PATIENT_ELEMENT.get(str(rtype))
    if element is None:
        return False
    ref = resource.get(element)
    return isinstance(ref, dict) and ref.get("reference") == f"Patient/{patient_id}"
