"""Offline view of the committed cohort bundles for the oracle (SRS-021).

Architecture.md section 4.4.3. The oracle reads the bundles that the loader puts on the FHIR
server and never contacts it (RC-001: the loader verifies the server against the manifest).
Recorded decimals are kept exactly (``decimal.Decimal``).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from fhir_agent.fhir.errors import ManifestError
from fhir_agent.fhir.manifest import (
    MANIFEST_FILE_NAME,
    GeneratorInfo,
    read_manifest,
    sha256_bytes,
)
from fhir_agent_eval.items import DatasetError

Resource = dict[str, Any]

PATIENT_FILE_PREFIX: Final = "patient-"


@dataclass(frozen=True)
class PatientRecord:
    """Every resource of one patient bundle, grouped by type, in bundle order."""

    patient_id: str
    patient: Resource
    resources: Mapping[str, tuple[Resource, ...]]
    medications: Mapping[str, Resource]

    def of_type(self, resource_type: str) -> tuple[Resource, ...]:
        return self.resources.get(resource_type, ())


@dataclass(frozen=True)
class CohortView:
    reference_date: date
    manifest_sha256: str
    generator: GeneratorInfo
    seed: int
    patients: Mapping[str, PatientRecord]


def local_date(value: str) -> date:
    """The calendar date as written in the recorded string (first 10 characters), no UTC shift."""
    try:
        return date.fromisoformat(value[:10])
    except ValueError as exc:
        raise DatasetError(f"not a date: {value!r}") from exc


def instant(value: str) -> datetime:
    """The full instant for ordering; values without an offset are taken as UTC."""
    try:
        parsed = (
            datetime.fromisoformat(value)
            if len(value) > 10
            else datetime.fromisoformat(value + "T00:00:00")
        )
    except ValueError as exc:
        raise DatasetError(f"not a date-time: {value!r}") from exc
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def window_12m(reference: date) -> tuple[date, date]:
    """(start, end) of "the last 12 months": the same day one year earlier, up to the reference."""
    try:
        start = reference.replace(year=reference.year - 1)
    except ValueError:  # 29 February
        start = reference.replace(year=reference.year - 1, day=28)
    return start, reference


def window_is_clear(dates: list[date], reference: date) -> bool:
    """Boundary guard: no event within a day of the window start or on/after the reference."""
    start, _ = window_12m(reference)
    return not any(abs((d - start).days) <= 1 or d >= reference for d in dates)


def in_window(d: date, reference: date) -> bool:
    start, end = window_12m(reference)
    return start <= d <= end


def load_cohort_view(bundles_dir: Path) -> CohortView:
    """Read the manifest, check every listed file's SHA-256, group resources by patient."""
    try:
        manifest = read_manifest(bundles_dir / MANIFEST_FILE_NAME)
    except ManifestError as exc:
        raise DatasetError(str(exc)) from exc
    manifest_sha = sha256_bytes((bundles_dir / MANIFEST_FILE_NAME).read_bytes())
    listed = {b.file for b in manifest.bundles}
    for path in sorted(bundles_dir.iterdir()):
        if path.name != MANIFEST_FILE_NAME and path.name not in listed:
            raise DatasetError(f"cohort file {path.name} is not listed in the manifest")
    patients: dict[str, PatientRecord] = {}
    for entry in manifest.bundles:
        try:
            data = (bundles_dir / entry.file).read_bytes()
        except OSError as exc:
            raise DatasetError(f"cohort file {entry.file} cannot be read") from exc
        if sha256_bytes(data) != entry.sha256:
            raise DatasetError(f"cohort file {entry.file} differs from the manifest digest")
        if not entry.file.startswith(PATIENT_FILE_PREFIX):
            continue
        record = _record(entry.file, data)
        patients[record.patient_id] = record
    return CohortView(
        reference_date=manifest.reference_date,
        manifest_sha256=manifest_sha,
        generator=manifest.generator,
        seed=manifest.seed,
        patients=dict(sorted(patients.items())),
    )


def _record(name: str, data: bytes) -> PatientRecord:
    try:
        bundle = json.loads(data, parse_float=Decimal)
    except ValueError as exc:
        raise DatasetError(f"cohort file {name} is not valid JSON") from exc
    grouped: dict[str, list[Resource]] = {}
    for entry in bundle.get("entry", []):
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if isinstance(resource, dict) and isinstance(resource.get("resourceType"), str):
            grouped.setdefault(resource["resourceType"], []).append(resource)
    patient_list = grouped.get("Patient", [])
    if len(patient_list) != 1 or not isinstance(patient_list[0].get("id"), str):
        raise DatasetError(f"cohort file {name} must hold exactly one Patient")
    meds = {str(m["id"]): m for m in grouped.get("Medication", []) if "id" in m}
    return PatientRecord(
        patient_id=patient_list[0]["id"],
        patient=patient_list[0],
        resources={k: tuple(v) for k, v in grouped.items()},
        medications=meds,
    )
