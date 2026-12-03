"""Fixtures of the eval requirement tests: a cohort with invented content (SRS-021, SRS-022).

Four patients written as bundles with a manifest built by ``build_manifest``, and a fixture
interaction table with its own digest. Reference date 2027-03-15, so the 12-month window
starts 2026-03-15. Nothing here reads the committed cohort, the committed table or the
committed datasets. What each patient is meant to exercise:

- ZELDA: complete record; a listed interaction pair (the only active pair).
- YORICK: two weights at the same instant with different values; an encounter one day after
  the window start; two active requests with the same display; no allergy record.
- XIMENA: two heights whose local dates and instants order differently; an unlisted pair.
- WENDELL: no gender; an active request whose code the table does not know.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from fhir_agent.fhir.manifest import GeneratorInfo, build_manifest, manifest_to_bytes

REFERENCE = date(2027, 3, 15)
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"

ZELDA, YORICK, XIMENA, WENDELL = "rq-zelda", "rq-yorick", "rq-ximena", "rq-wendell"
ALL_PATIENTS = (ZELDA, YORICK, XIMENA, WENDELL)

# code, recorded display
BORBASTATIN = ("900001", "Borbastatin 10 MG Oral Tablet")
QUILODIPINE = ("900002", "Quilodipine 5 MG Oral Tablet")
PARAFEN = ("900003", "Parafen 325 MG Oral Tablet")
UNKNOWN = ("999999", "Madeupstatin 1 MG Oral Tablet")
OLDDRUG = ("900004", "Oldpril 20 MG Oral Tablet")

TABLE_DATA: dict[str, Any] = {
    "table_version": "3.2.1",
    "sources": {
        "src1": {
            "citation": "Invented Source 2020",
            "url": "https://example.test/src1",
            "licence": "CC0",
            "accessed": "2026-01-02",
            "set_id": "0a1b2c3d-0000-4000-8000-0123456789ab",
            "spl_version": "7",
            "effective_time": "20200102",
        }
    },
    "ingredients": {
        "borbastatin": {"rxnorm_codes": ["900001"], "synonyms": []},
        "quilodipine": {"rxnorm_codes": ["900002"], "synonyms": []},
        "parafen": {"rxnorm_codes": ["900003"], "synonyms": []},
    },
    "entries": [
        {
            "id": "borba-quilo",
            "drug_a": {"label": "Borbastatin", "ingredients": ["borbastatin"]},
            "drug_b": {"label": "Quilodipine", "ingredients": ["quilodipine"]},
            "interaction": "Increased exposure",
            "severity": "label section: Warnings",
            "source": "src1",
            "source_location": "Table 2, row 4",
            "added_in": "1.0.0",
        }
    ],
}


def _concept(system: str, code: str, display: str) -> dict[str, Any]:
    return {"coding": [{"system": system, "code": code, "display": display}], "text": display}


def _patient(
    pid: str, family: str, given: str, birth: str | None, gender: str | None
) -> dict[str, Any]:
    patient: dict[str, Any] = {
        "resourceType": "Patient",
        "id": pid,
        "name": [{"use": "official", "family": family, "given": [given]}],
    }
    if birth is not None:
        patient["birthDate"] = birth
    if gender is not None:
        patient["gender"] = gender
    return patient


def _obs(
    pid: str, oid: str, code: str, display: str, value: str, unit: str, when: str
) -> dict[str, Any]:
    return {
        "resourceType": "Observation",
        "id": oid,
        "code": _concept("http://loinc.org", code, display),
        "subject": {"reference": f"Patient/{pid}"},
        "effectiveDateTime": when,
        # a JSON number token as recorded, written by _dump
        "valueQuantity": {"value": f"@@{value}@@", "unit": unit, "code": unit},
    }


def _request(
    pid: str, rid: str, status: str, drug: tuple[str, str], medication_id: str | None = None
) -> list[dict[str, Any]]:
    request: dict[str, Any] = {
        "resourceType": "MedicationRequest",
        "id": rid,
        "status": status,
        "subject": {"reference": f"Patient/{pid}"},
    }
    if medication_id is None:
        request["medicationCodeableConcept"] = _concept(RXNORM, *drug)
        return [request]
    request["medicationReference"] = {"reference": f"Medication/{medication_id}"}
    medication = {
        "resourceType": "Medication",
        "id": medication_id,
        "code": _concept(RXNORM, *drug),
    }
    return [medication, request]


def _condition(
    pid: str, cid: str, status: str, code: str, display: str, onset: str
) -> dict[str, Any]:
    return {
        "resourceType": "Condition",
        "id": cid,
        "clinicalStatus": {"coding": [{"code": status}]},
        "code": _concept("http://snomed.info/sct", code, display),
        "subject": {"reference": f"Patient/{pid}"},
        "onsetDateTime": onset,
    }


def _encounter(pid: str, eid: str, start: str) -> dict[str, Any]:
    return {
        "resourceType": "Encounter",
        "id": eid,
        "subject": {"reference": f"Patient/{pid}"},
        "period": {"start": start},
    }


def fixture_resources() -> dict[str, list[dict[str, Any]]]:
    weight = ("29463-7", "Body Weight")
    height = ("8302-2", "Body Height")
    zelda: list[dict[str, Any]] = [
        _patient(ZELDA, "Quill7", "Zelda3", "1971-08-09", "female"),
        _obs(ZELDA, "oz1", *weight, "91.25", "kg", "2027-01-20T10:00:00+01:00"),
        _obs(ZELDA, "oz2", *weight, "88", "kg", "2026-06-01T10:00:00+02:00"),
        _obs(ZELDA, "oz3", *weight, "85.5", "kg", "2024-02-02T10:00:00+01:00"),
        # Gout: active twice (one onset in the window, one long before); Cough: resolved
        _condition(ZELDA, "cz1", "active", "90001", "Gout (disorder)", "2026-10-10T08:00:00Z"),
        _condition(ZELDA, "cz2", "active", "90001", "Gout (disorder)", "2019-03-01T08:00:00Z"),
        _condition(ZELDA, "cz3", "resolved", "90002", "Cough (finding)", "2020-01-01T08:00:00Z"),
        _encounter(ZELDA, "ez1", "2026-05-05T09:00:00+02:00"),
        _encounter(ZELDA, "ez2", "2026-09-09T09:00:00+02:00"),
        _encounter(ZELDA, "ez3", "2027-01-20T09:00:00+01:00"),
        _encounter(ZELDA, "ez4", "2025-01-01T09:00:00+01:00"),
        *_request(ZELDA, "rz1", "active", BORBASTATIN),
        *_request(ZELDA, "rz2", "active", QUILODIPINE, medication_id="mz2"),
        *_request(ZELDA, "rz3", "stopped", OLDDRUG),
        {
            "resourceType": "AllergyIntolerance",
            "id": "az1",
            "patient": {"reference": f"Patient/{ZELDA}"},
            "code": _concept("http://snomed.info/sct", "91936005", "Allergy to penicillin"),
        },
    ]
    yorick: list[dict[str, Any]] = [
        _patient(YORICK, "Vane", "Yorick", "1965-02-28", "male"),
        _obs(YORICK, "oy1", *weight, "80", "kg", "2026-04-01T10:00:00Z"),
        _obs(YORICK, "oy2", *weight, "81", "kg", "2026-04-01T10:00:00Z"),
        _encounter(YORICK, "ey1", "2026-03-16T09:00:00Z"),
        _encounter(YORICK, "ey2", "2026-08-01T09:00:00Z"),
        *_request(YORICK, "ry1", "active", BORBASTATIN),
        *_request(YORICK, "ry2", "active", BORBASTATIN),
        {
            "resourceType": "Immunization",
            "id": "iy1",
            "patient": {"reference": f"Patient/{YORICK}"},
            "vaccineCode": _concept("http://hl7.org/fhir/sid/cvx", "140", "Influenza vaccine"),
            "occurrenceDateTime": "2026-10-10T10:00:00Z",
        },
    ]
    ximena: list[dict[str, Any]] = [
        _patient(XIMENA, "Orr", "Ximena", "1990-04-04", "female"),
        # the second value is the later instant (2027-01-01T04:00Z against 2026-12-31T22:30Z)
        # although its local date is the earlier one
        _obs(XIMENA, "ox1", *height, "165.5", "cm", "2027-01-01T00:30:00+02:00"),
        _obs(XIMENA, "ox2", *height, "166", "cm", "2026-12-31T23:00:00-05:00"),
        *_request(XIMENA, "rx1", "active", BORBASTATIN),
        *_request(XIMENA, "rx2", "active", PARAFEN),
    ]
    wendell: list[dict[str, Any]] = [
        _patient(WENDELL, "Park", "Wendell", "1982-12-12", None),
        *_request(WENDELL, "rw1", "active", UNKNOWN),
    ]
    return {ZELDA: zelda, YORICK: yorick, XIMENA: ximena, WENDELL: wendell}


def _dump(resources: list[dict[str, Any]]) -> bytes:
    entries = [{"resource": r, "request": {"method": "PUT"}} for r in resources]
    text = json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": entries}, indent=1)
    return text.replace('"@@', "").replace('@@"', "").encode("utf-8")


@dataclass(frozen=True)
class Cohort:
    """A written fixture: bundle directory, table file and the resources it was made from."""

    root: Path
    table: Path
    resources: dict[str, list[dict[str, Any]]]
    files: dict[str, bytes] = field(default_factory=dict)


def write_cohort(root: Path, resources: dict[str, list[dict[str, Any]]]) -> Cohort:
    root.mkdir(parents=True, exist_ok=True)
    files: dict[str, bytes] = {"organizations.json": b'{"resourceType":"Bundle","entry":[]}'}
    for pid, items in resources.items():
        files[f"patient-{pid}.json"] = _dump(items)
    for name, data in files.items():
        (root / name).write_bytes(data)
    manifest = build_manifest(
        files,
        generator=GeneratorInfo("Synthea", "0.0.0-test", "0" * 64),
        seed=1,
        clinician_seed=1,
        reference_date=REFERENCE,
        configuration={},
    )
    (root / "manifest.json").write_bytes(manifest_to_bytes(manifest))
    table = root.parent / f"{root.name}-table.json"
    table.write_bytes(json.dumps(TABLE_DATA, indent=1).encode("utf-8"))
    return Cohort(root, table, resources, files)


@pytest.fixture
def make_cohort(tmp_path: Path) -> Callable[..., Cohort]:
    """``make_cohort(mutate=None)``: write the fixture cohort; ``mutate`` edits the resources."""
    counter = {"n": 0}

    def make(
        mutate: Callable[[dict[str, list[dict[str, Any]]]], None] | None = None,
    ) -> Cohort:
        counter["n"] += 1
        resources = fixture_resources()
        if mutate is not None:
            mutate(resources)
        return write_cohort(tmp_path / f"cohort{counter['n']}", resources)

    return make


@pytest.fixture
def cohort(make_cohort: Callable[..., Cohort]) -> Cohort:
    return make_cohort()
