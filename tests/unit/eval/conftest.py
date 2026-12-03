"""Fixture cohort with invented content for the oracle tests (SRS-021, SRS-022).

Four patients, written as bundles with a manifest built by ``build_manifest``. RxNorm codes
come from the committed interaction table (simvastatin and amlodipine are a listed pair;
acetaminophen appears in no entry). Reference date 2026-12-01, so the window starts 2025-12-01.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from fhir_agent.fhir.manifest import GeneratorInfo, build_manifest, manifest_to_bytes

REFERENCE = datetime.date(2026, 12, 1)
SIMVASTATIN = ("312961", "Simvastatin 20 MG Oral Tablet")
AMLODIPINE = ("308136", "Amlodipine 5 MG Oral Tablet")
ACETAMINOPHEN = ("209387", "Acetaminophen 325 MG Oral Tablet")
UNKNOWN_DRUG = ("999999", "Madeupstatin 1 MG Oral Tablet")

P1 = "p1-0000"
P2 = "p2-0000"
P3 = "p3-0000"
P4 = "p4-0000"


def _concept(system: str, code: str, display: str) -> dict[str, Any]:
    return {"coding": [{"system": system, "code": code, "display": display}], "text": display}


def _name(use: str, family: str, given: list[str], prefix: str = "Mrs.") -> dict[str, Any]:
    return {"use": use, "family": family, "given": given, "prefix": [prefix]}


def _obs(
    pid: str, oid: str, code: str, display: str, value: str, unit: str, when: str
) -> dict[str, Any]:
    # the value is written as a JSON number token so that the loader keeps it as recorded
    return {
        "resourceType": "Observation",
        "id": oid,
        "code": _concept("http://loinc.org", code, display),
        "subject": {"reference": f"Patient/{pid}"},
        "effectiveDateTime": when,
        "valueQuantity": {"value": f"@@{value}@@", "unit": unit, "code": unit},
    }


def _request(
    pid: str, rid: str, status: str, drug: tuple[str, str], via_medication: str | None = None
) -> list[dict[str, Any]]:
    rxnorm = "http://www.nlm.nih.gov/research/umls/rxnorm"
    base: dict[str, Any] = {
        "resourceType": "MedicationRequest",
        "id": rid,
        "status": status,
        "subject": {"reference": f"Patient/{pid}"},
    }
    if via_medication is None:
        base["medicationCodeableConcept"] = _concept(rxnorm, *drug)
        return [base]
    base["medicationReference"] = {"reference": f"Medication/{via_medication}"}
    medication = {
        "resourceType": "Medication",
        "id": via_medication,
        "code": _concept(rxnorm, *drug),
    }
    return [medication, base]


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


def _patient(
    pid: str, names: list[dict[str, Any]], birth: str | None, gender: str | None
) -> dict[str, Any]:
    patient: dict[str, Any] = {"resourceType": "Patient", "id": pid, "name": names}
    if birth is not None:
        patient["birthDate"] = birth
    if gender is not None:
        patient["gender"] = gender
    return patient


def fixture_resources() -> dict[str, list[dict[str, Any]]]:
    """Resources per patient; the comments state what each case is meant to exercise."""
    w, loinc_w = "29463-7", "Body Weight"
    p1: list[dict[str, Any]] = [
        _patient(
            P1,
            [
                _name("official", "Smith2", ["Alice1", "Beth3"]),
                _name("maiden", "Jones4", ["Alice1"]),
            ],
            "1980-03-04",
            "female",
        ),
        # latest weight 2026-05-14 (UTC instant 08:00), older ones before the window
        _obs(P1, "o1", w, loinc_w, "70.50", "kg", "2026-05-14T10:00:00+02:00"),
        _obs(P1, "o2", w, loinc_w, "68", "kg", "2025-01-01T10:00:00+01:00"),
        _obs(P1, "o3", w, loinc_w, "69.2", "kg", "2025-11-01T10:00:00+01:00"),
        # active: hypertension (+ same code twice), resolved: bronchitis
        _condition(
            P1, "c1", "active", "38341003", "Hypertension (disorder)", "2026-03-01T08:00:00Z"
        ),
        _condition(
            P1, "c2", "active", "38341003", "Hypertension (disorder)", "2019-03-01T08:00:00Z"
        ),
        _condition(
            P1, "c3", "resolved", "10509002", "Acute bronchitis (disorder)", "2020-01-01T08:00:00Z"
        ),
        _condition(P1, "c4", "active", "44054006", "Diabetes (disorder)", "2026-01-15T08:00:00Z"),
        _condition(
            P1, "c5", "resolved", "59621000", "Essential hypertension", "2020-05-05T08:00:00Z"
        ),
        # encounters: two inside the window, two outside
        _encounter(P1, "e1", "2026-02-01T09:00:00+01:00"),
        _encounter(P1, "e2", "2026-06-01T09:00:00+02:00"),
        _encounter(P1, "e3", "2024-01-01T09:00:00+01:00"),
        _encounter(P1, "e4", "2025-06-01T09:00:00+02:00"),
        # simvastatin and amlodipine active (listed pair), acetaminophen active (unlisted pairs)
        *_request(P1, "r1", "active", SIMVASTATIN),
        *_request(P1, "r2", "active", AMLODIPINE, via_medication="m2"),
        *_request(P1, "r3", "active", ACETAMINOPHEN),
        *_request(P1, "r4", "stopped", UNKNOWN_DRUG),
        {
            "resourceType": "AllergyIntolerance",
            "id": "a1",
            "patient": {"reference": f"Patient/{P1}"},
            "code": _concept("http://snomed.info/sct", "91936005", "Allergy to penicillin"),
        },
        {
            "resourceType": "Immunization",
            "id": "i1",
            "patient": {"reference": f"Patient/{P1}"},
            "vaccineCode": _concept("http://hl7.org/fhir/sid/cvx", "140", "Influenza vaccine"),
            "occurrenceDateTime": "2025-10-10T10:00:00Z",
        },
    ]
    p2: list[dict[str, Any]] = [
        _patient(P2, [_name("official", "Brown5", ["Bob6"], "Mr.")], "1975-07-08", "male"),
        # same latest instant, different values: not determined
        _obs(P2, "o4", w, loinc_w, "80", "kg", "2026-04-01T10:00:00Z"),
        _obs(P2, "o5", w, loinc_w, "81", "kg", "2026-04-01T10:00:00Z"),
        # an encounter one day after the window start: the count is not determined
        _encounter(P2, "e5", "2025-12-02T09:00:00Z"),
        _encounter(P2, "e6", "2026-03-01T09:00:00Z"),
        # an active request whose code the table does not know: no medication list item
        *_request(P2, "r5", "active", UNKNOWN_DRUG),
        *_request(P2, "r6", "active", SIMVASTATIN),
    ]
    p3: list[dict[str, Any]] = [
        _patient(P3, [_name("official", "Smith7", ["Carla8"])], "1990-01-02", "female"),
        # a latest value in the same local day, different offset, the later instant wins
        _obs(P3, "o6", "8302-2", "Body Height", "165.5", "cm", "2026-01-01T00:30:00+02:00"),
        _obs(P3, "o7", "8302-2", "Body Height", "166", "cm", "2025-12-31T23:00:00-05:00"),
        _encounter(P3, "e7", "2026-05-05T09:00:00Z"),
    ]
    p4: list[dict[str, Any]] = [
        _patient(P4, [_name("official", "Dupont9", ["Émile10"], "Mr.")], "1960-12-31", "male"),
    ]
    return {P1: p1, P2: p2, P3: p3, P4: p4}


def _dump(resources: list[dict[str, Any]]) -> bytes:
    entries = [{"resource": r, "request": {"method": "PUT"}} for r in resources]
    text = json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": entries}, indent=1)
    # numbers recorded as JSON number tokens (not strings), so that decimals are read exactly
    return text.replace('"@@', "").replace('@@"', "").encode("utf-8")


@dataclass(frozen=True)
class Fixture:
    root: Path
    files: dict[str, bytes]


def write_cohort(root: Path, resources: dict[str, list[dict[str, Any]]]) -> Fixture:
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
    return Fixture(root, files)


@pytest.fixture
def make_cohort(tmp_path: Path) -> Callable[..., Fixture]:
    """``make_cohort(mutate=None)``: write the fixture cohort; ``mutate`` edits the resources."""
    counter = {"n": 0}

    def make(
        mutate: Callable[[dict[str, list[dict[str, Any]]]], None] | None = None,
    ) -> Fixture:
        counter["n"] += 1
        resources = fixture_resources()
        if mutate is not None:
            mutate(resources)
        return write_cohort(tmp_path / f"cohort{counter['n']}", resources)

    return make


@pytest.fixture
def cohort(make_cohort: Callable[..., Fixture]) -> Fixture:
    return make_cohort()


# ---- evaluation items and run records for the scoring, runner and report tests ----------


def usage_dict(i: int = 0, o: int = 0, cw: int = 0, cr: int = 0) -> dict[str, int]:
    return {
        "input_tokens": i,
        "output_tokens": o,
        "cache_creation_input_tokens": cw,
        "cache_read_input_tokens": cr,
    }


def make_record_dict(
    answer: str = "",
    citations: tuple[str, ...] = (),
    *,
    refused: bool = False,
    cause: str | None = None,
    raw: dict[str, Any] | None = None,
    retrieved: tuple[str, ...] = (),
    usage: dict[str, int] | None = None,
    duration: float = 1.0,
    tool_calls: int = 0,
    truncated: int = 0,
    provider_error: bool = False,
    run_id: str = "r",
    prompt_sha: str = "p" * 64,
) -> dict[str, Any]:
    """A run record with the fields the evaluation reads (architecture 4.3.10, record v2)."""
    calls = [{"index": n, "name": "get_x", "complete": n >= truncated} for n in range(tool_calls)]
    raw_answer = raw
    if raw_answer is None and not provider_error:
        raw_answer = {
            "answer": answer,
            "citations": list(citations),
            "refused": refused,
            "refusal_reason": "",
        }
    return {
        "record_version": 2,
        "run_id": run_id,
        "question": "q",
        "reference_date": "2026-12-01",
        "duration_s": duration,
        "model": {"provider": "fake", "settings": {"model_id": "fake-model"}},
        "digests": {
            "system_prompt_sha256": prompt_sha,
            "tools_sha256": "t" * 64,
            "interaction_table_sha256": "i" * 64,
        },
        "tool_names": ["get_x", "submit_answer"],
        "turns": [],
        "tool_calls": calls,
        "retrieved_references": sorted(retrieved),
        "raw_answer": raw_answer,
        "accepted_answer": {
            "answer": answer,
            "citations": list(citations),
            "refused": refused,
            "refusal_reason": "",
            "refusal_cause": cause if refused else None,
        },
        "provider_error": {"error_type": "X", "status_code": None, "request_id": None}
        if provider_error
        else None,
        "usage_total": usage or usage_dict(),
    }


@pytest.fixture
def make_record() -> Callable[..., dict[str, Any]]:
    return make_record_dict


@pytest.fixture
def prices() -> Any:
    from decimal import Decimal

    from fhir_agent_eval.budget import Prices

    return Prices(Decimal("0.10"), Decimal("0.50"), Decimal("0.125"), Decimal("0.01"))
