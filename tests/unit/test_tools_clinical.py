"""Unit tests of the seven tool functions with a fake FhirReader."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest

from fhir_agent.fhir.client import SearchResult
from fhir_agent.fhir.errors import FhirHttpError
from fhir_agent.tools import clinical
from fhir_agent.tools.result import ToolResult

Params = Sequence[tuple[str, str]]


class FakeReader:
    def __init__(self, answers: dict[str, Callable[[Params], SearchResult] | SearchResult]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, list[tuple[str, str]]]] = []

    def search(self, resource_type: str, params: Params) -> SearchResult:
        self.calls.append((resource_type, list(params)))
        answer = self.answers[resource_type]
        return answer(params) if callable(answer) else answer


def _res(rtype: str, rid: str, **extra: Any) -> dict[str, Any]:
    return {"resourceType": rtype, "id": rid, **extra}


def _sr(
    rtype: str, matches: list[dict[str, Any]], included: list[dict[str, Any]] | None = None
) -> SearchResult:
    return SearchResult(rtype, tuple(matches), tuple(included or []), 1)


PATIENT = _res(
    "Patient", "p1", name=[{"family": "Grady603"}], gender="male", birthDate="1980-01-02"
)


def _obs(i: int, patient: str = "p1", when: str = "2020-01-01") -> dict[str, Any]:
    return _res(
        "Observation",
        f"o{i:04d}",
        subject={"reference": f"Patient/{patient}"},
        effectiveDateTime=when,
    )


def test_overview() -> None:
    reader = FakeReader({"Patient": _sr("Patient", [{**PATIENT, "deceasedBoolean": False}])})
    result = clinical.get_patient_overview(reader, "Patient/p1")
    assert result.patient_id == "p1" and result.limit == 1 and result.total == 1
    assert result.items[0]["reference"] == "Patient/p1" and "deceasedBoolean" in result.items[0]
    assert reader.calls == [("Patient", [("_id", "p1")])]


def test_unknown_patient() -> None:
    reader = FakeReader({"Patient": _sr("Patient", [])})
    result = clinical.get_allergies(reader, "nope")
    assert result.error is not None and result.error.cause == "patient_not_found"
    assert [c[0] for c in reader.calls] == ["Patient"]  # no list query


def test_invalid_patient_id_makes_no_request() -> None:
    reader = FakeReader({})
    for bad in ("", "   ", "a/b"):
        result = clinical.get_conditions(reader, bad)
        assert result.error is not None and result.error.cause == "invalid_argument"
    assert reader.calls == []


def test_list_scoping_counts_and_cut() -> None:
    matches = [_obs(i) for i in range(60)] + [_obs(100, "p2"), _res("Observation", "nosubj")]
    reader = FakeReader(
        {"Patient": _sr("Patient", [PATIENT]), "Observation": _sr("Observation", matches)}
    )
    result = clinical.get_observations(reader, "p1")
    assert (result.total, result.returned, result.limit) == (60, 50, 50)
    assert result.excluded_other_patient == 2 and not result.complete
    assert all("o0100" not in i["reference"] for i in result.items)
    assert reader.calls[1] == ("Observation", [("patient", "Patient/p1")])


def test_most_recent_first() -> None:
    matches = [_obs(1, when="2019-01-01"), _obs(2, when="2021-01-01"), _obs(3, when="2020-01-01")]
    reader = FakeReader(
        {"Patient": _sr("Patient", [PATIENT]), "Observation": _sr("Observation", matches)}
    )
    result = clinical.get_observations(reader, "p1")
    assert [i["id"] for i in result.items] == ["o0002", "o0003", "o0001"]


def test_observation_filters_become_query() -> None:
    reader = FakeReader(
        {"Patient": _sr("Patient", [PATIENT]), "Observation": _sr("Observation", [])}
    )
    result = clinical.get_observations(
        reader, "p1", code="http://loinc.org|4548-4", category="laboratory",
        date_from="2020-01-01", date_to="2020-12-31",
    )  # fmt: skip
    assert result.total == 0 and result.complete and result.status == "ok"
    assert reader.calls[1][1] == [
        ("patient", "Patient/p1"), ("code", "http://loinc.org|4548-4"), ("category", "laboratory"),
        ("date", "ge2020-01-01"), ("date", "le2020-12-31"),
    ]  # fmt: skip
    assert result.filters["code"] == "http://loinc.org|4548-4"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"category": "bogus"},
        {"code": "a b"},
        {"code": "a,b"},
        {"date_from": "2020-02-30"},
        {"date_from": "20200101"},
        {"date_from": "2021-01-01", "date_to": "2020-01-01"},
    ],
)
def test_observation_invalid_filters(kwargs: dict[str, str]) -> None:
    reader = FakeReader({})
    result = clinical.get_observations(reader, "p1", **kwargs)
    assert result.error is not None and result.error.cause == "invalid_argument"
    assert reader.calls == []


def test_medications_resolve_included() -> None:
    med = _res("Medication", "m1", code={"text": "Aspirin"})
    req1 = _res(
        "MedicationRequest",
        "r1",
        subject={"reference": "Patient/p1"},
        medicationReference={"reference": "Medication/m1"},
        authoredOn="2020-01-01",
    )
    req2 = _res(
        "MedicationRequest",
        "r2",
        subject={"reference": "Patient/p1"},
        medicationCodeableConcept={"text": "X"},
        authoredOn="2021-01-01",
    )
    reader = FakeReader(
        {
            "Patient": _sr("Patient", [PATIENT]),
            "MedicationRequest": _sr("MedicationRequest", [req1, req2], [med]),
        }
    )
    result = clinical.get_medications(reader, "p1", status="active")
    assert reader.calls[1][1] == [
        ("patient", "Patient/p1"),
        ("status", "active"),
        ("_include", "MedicationRequest:medication"),
    ]
    assert [i["id"] for i in result.items] == ["r2", "r1"]
    assert result.items[1]["resolvedMedication"] == {
        "reference": "Medication/m1",
        "code": {"text": "Aspirin"},
    }
    assert "resolvedMedication" not in result.items[0]


def test_medication_not_included_fails_closed() -> None:
    req = _res(
        "MedicationRequest",
        "r1",
        subject={"reference": "Patient/p1"},
        medicationReference={"reference": "Medication/m1"},
    )
    reader = FakeReader(
        {"Patient": _sr("Patient", [PATIENT]), "MedicationRequest": _sr("MedicationRequest", [req])}
    )
    result = clinical.get_medications(reader, "p1")
    assert (
        result.error is not None and result.error.cause == "invalid_response" and not result.items
    )


def test_duplicate_and_wrong_type_are_invalid_response() -> None:
    dup = FakeReader(
        {
            "Patient": _sr("Patient", [PATIENT]),
            "Observation": _sr("Observation", [_obs(1), _obs(1)]),
        }
    )
    assert _cause(clinical.get_observations(dup, "p1")) == "invalid_response"
    wrong = FakeReader(
        {"Patient": _sr("Patient", [PATIENT]), "Condition": _sr("Condition", [_obs(1)])}
    )
    assert _cause(clinical.get_conditions(wrong, "p1")) == "invalid_response"


def _cause(result: ToolResult) -> str | None:
    return None if result.error is None else str(result.error.cause)


def test_failure_on_list_query_gives_error_without_items() -> None:
    def boom(params: Params) -> SearchResult:
        raise FhirHttpError(500, "u", "boom")

    reader = FakeReader({"Patient": _sr("Patient", [PATIENT]), "Encounter": boom})
    result = clinical.get_encounters(reader, "p1")
    assert result.error is not None and result.error.http_status == 500 and result.items == ()


def test_allergies_and_conditions_queries() -> None:
    reader = FakeReader({
        "Patient": _sr("Patient", [PATIENT]),
        "AllergyIntolerance": _sr("AllergyIntolerance", [_res("AllergyIntolerance", "a1", patient={"reference": "Patient/p1"}, recordedDate="2020-01-01")]),
        "Condition": _sr("Condition", []),
    })  # fmt: skip
    assert clinical.get_allergies(reader, "p1").total == 1
    result = clinical.get_conditions(reader, "p1", clinical_status="active")
    assert reader.calls[-1][1] == [("patient", "Patient/p1"), ("clinical-status", "active")]
    assert result.filters == {"clinical_status": "active"}


def test_search_patients() -> None:
    other = _res("Patient", "p0", name=[{"family": "Grady603"}])
    reader = FakeReader({"Patient": _sr("Patient", [PATIENT, other])})
    result = clinical.search_patients(reader, name="  grady  Jo ", birth_date="1980-01-02")
    assert reader.calls[0][1] == [("name", "grady"), ("name", "Jo"), ("birthdate", "1980-01-02")]
    assert [i["id"] for i in result.items] == ["p0", "p1"]  # sorted by reference, none chosen
    assert result.patient_id is None and "none has been chosen" in result.message
    assert set(result.items[1]) == {"reference", "id", "name", "gender", "birthDate"}


def test_search_patients_validation_and_empty() -> None:
    reader = FakeReader({"Patient": _sr("Patient", [])})
    for kwargs in (
        {},
        {"name": "   "},
        {"name": "a b c d e"},
        {"name": "x" * 101},
        {"birth_date": "1980-13-01"},
    ):
        assert _cause(clinical.search_patients(reader, **kwargs)) == "invalid_argument"
    assert reader.calls == []
    empty = clinical.search_patients(reader, name="zzz")
    assert empty.status == "ok" and empty.total == 0 and empty.complete
