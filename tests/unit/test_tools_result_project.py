"""Unit tests of the envelope, error mapping, scoping helpers and projection."""

from __future__ import annotations

import json

import pytest

from fhir_agent.fhir.errors import (
    FhirHttpError,
    FhirResponseError,
    FhirTimeoutError,
    FhirUnavailableError,
    HostNotAllowedError,
    SearchLimitError,
)
from fhir_agent.tools.project import project, sort_resources
from fhir_agent.tools.result import ErrorCause, ToolError, ToolResult, dumps, error_from_exception
from fhir_agent.tools.scope import InvalidArgumentError, belongs_to, validate_patient_id


def _ok(n: int, total: int, limit: int = 50) -> ToolResult:
    items = tuple({"reference": f"Observation/{i}", "id": str(i)} for i in range(n))
    return ToolResult("get_observations", "p1", {}, items, total, limit)


def test_complete_and_incomplete() -> None:
    assert _ok(3, 3).complete
    partial = _ok(2, 5)
    assert not partial.complete and partial.returned == 2
    empty = _ok(0, 0)
    assert empty.status == "ok" and empty.complete


def test_invariants() -> None:
    with pytest.raises(ValueError):
        _ok(3, 2)
    with pytest.raises(ValueError):
        _ok(3, 3, limit=2)
    err = ToolError(ErrorCause.TIMEOUT, "x")
    with pytest.raises(ValueError):
        ToolResult("t", None, {}, (), 0, 50, error=err)
    with pytest.raises(ValueError):
        ToolResult("t", None, {}, ({"reference": "A/1"},), None, 50, error=err)


def test_json_shape_and_key_order() -> None:
    body = json.loads(dumps(_ok(1, 2)))
    assert list(body) == [
        "tool", "status", "patient_id", "filters", "total", "returned", "complete",
        "limit", "excluded_other_patient", "message", "items", "error",
    ]  # fmt: skip
    assert body["complete"] is False and body["error"] is None
    failed = ToolResult(
        "t", "p", {}, (), None, 50, error=ToolError(ErrorCause.HTTP_ERROR, "d", 500)
    )
    body = json.loads(dumps(failed))
    assert body["status"] == "error" and body["error"]["http_status"] == 500
    assert body["items"] == [] and body["total"] is None and "no data" in body["message"]


def test_several_patients_message() -> None:
    items = ({"reference": "Patient/1"}, {"reference": "Patient/2"})
    result = ToolResult("search_patients", None, {}, items, 2, 50)
    assert "none has been chosen" in result.message


@pytest.mark.parametrize(
    ("exc", "cause"),
    [
        (HostNotAllowedError("x", ["localhost"]), ErrorCause.HOST_NOT_ALLOWED),
        (FhirTimeoutError("u"), ErrorCause.TIMEOUT),
        (FhirUnavailableError("u"), ErrorCause.UNAVAILABLE),
        (FhirHttpError(200, "u", "d"), ErrorCause.HTTP_ERROR),
        (FhirResponseError("u", "d"), ErrorCause.INVALID_RESPONSE),
        (SearchLimitError("Observation", 5), ErrorCause.TOO_MANY_MATCHES),
    ],
)
def test_error_from_exception(exc: Exception, cause: ErrorCause) -> None:
    from fhir_agent.fhir.errors import FhirClientError

    assert isinstance(exc, FhirClientError)
    assert error_from_exception(exc).cause == cause


def test_http_status_kept_and_detail_truncated() -> None:
    err = error_from_exception(FhirHttpError(503, "u", "x" * 1000))
    assert err.http_status == 503 and len(err.detail) == 500


@pytest.mark.parametrize("raw", ["", "  ", "a/b", "x" * 65, "a b", "../x", "Patient/"])
def test_invalid_patient_ids(raw: str) -> None:
    with pytest.raises(InvalidArgumentError):
        validate_patient_id(raw)


def test_patient_prefix_stripped_once() -> None:
    assert validate_patient_id("Patient/abc-1.2") == "abc-1.2"
    with pytest.raises(InvalidArgumentError):
        validate_patient_id("Patient/Patient/abc")


def test_belongs_to_fails_closed() -> None:
    assert belongs_to({"resourceType": "Observation", "subject": {"reference": "Patient/a"}}, "a")
    assert not belongs_to(
        {"resourceType": "Observation", "subject": {"reference": "Patient/b"}}, "a"
    )
    assert not belongs_to({"resourceType": "Observation"}, "a")
    assert not belongs_to(
        {"resourceType": "Observation", "subject": {"reference": "http://x/Patient/a"}}, "a"
    )
    assert belongs_to(
        {"resourceType": "AllergyIntolerance", "patient": {"reference": "Patient/a"}}, "a"
    )
    assert belongs_to({"resourceType": "Patient", "id": "a"}, "a")
    assert not belongs_to({"resourceType": "Medication", "id": "a"}, "a")


def test_project_copies_whole_values_and_choice_elements() -> None:
    obs = {
        "resourceType": "Observation",
        "id": "o1",
        "meta": {"x": 1},
        "status": "final",
        "code": {"coding": [{"code": "1"}]},
        "valueQuantity": {"value": 5.10, "unit": "mg"},
        "effectiveDateTime": "2020-01-01T00:00:00+00:00",
        "valuedFoo": 1,
    }
    item = project(obs)
    assert item["reference"] == "Observation/o1" and item["id"] == "o1"
    assert item["valueQuantity"] == {"value": 5.10, "unit": "mg"}
    assert "meta" not in item and "valuedFoo" not in item and "interpretation" not in item
    item["code"]["coding"].append(1)
    assert len(obs["code"]["coding"]) == 1  # deep copy


def test_overview_projection_includes_deceased() -> None:
    patient = {"resourceType": "Patient", "id": "p", "gender": "male", "deceasedDateTime": "2020"}
    assert "deceasedDateTime" not in project(patient)
    assert project(patient, "PatientOverview")["deceasedDateTime"] == "2020"


def test_sort_desc_missing_last_ties_by_reference() -> None:
    def enc(i: str, start: str | None) -> dict[str, object]:
        return {"resourceType": "Encounter", "id": i, "period": {"start": start} if start else {}}

    ordered = sort_resources(
        [enc("c", None), enc("b", "2020-01-01"), enc("a", "2020-01-01"), enc("d", "2021-01-01T00:00:00Z"),
         enc("e", "garbage")],
        by_date=True,
    )  # fmt: skip
    assert [r["id"] for r in ordered] == ["d", "a", "b", "c", "e"]
