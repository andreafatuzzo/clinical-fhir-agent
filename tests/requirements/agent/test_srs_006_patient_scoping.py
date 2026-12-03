"""SRS-006: only the requested patient's resources are returned; patient ID required."""

from __future__ import annotations

import pytest

LIST_TOOLS = {
    "get_medications": "medication_request",
    "get_observations": "observation",
    "get_conditions": "condition",
    "get_allergies": "allergy",
    "get_encounters": "encounter",
}
RTYPE = {
    "get_medications": "MedicationRequest",
    "get_observations": "Observation",
    "get_conditions": "Condition",
    "get_allergies": "AllergyIntolerance",
    "get_encounters": "Encounter",
}


def _seed(fake, make, tool):
    build = getattr(make, LIST_TOOLS[tool])
    fake.add(make.patient("A"), make.patient("B", family="Jones"))
    fake.add(build("a1", "A"), build("a2", "A"), build("a3", "A"))
    fake.add(build("b1", "B"), build("b2", "B"))
    fake.leak_other_patients = True  # the fake ignores the patient filter


@pytest.mark.requirement("SRS-006")
@pytest.mark.parametrize("tool", sorted(LIST_TOOLS))
def test_foreign_resources_are_dropped_and_counted(fake, make, tool):
    """Fake returns A's and B's resources for a query on A: only A's come back."""
    _seed(fake, make, tool)
    is_error, env = fake.call(tool, {"patient_id": "A"})
    assert not is_error and env["status"] == "ok"
    refs = sorted(i["reference"] for i in env["items"])
    assert refs == [f"{RTYPE[tool]}/a{n}" for n in (1, 2, 3)]
    assert env["total"] == 3
    assert env["excluded_other_patient"] == 2
    assert env["patient_id"] == "A"


@pytest.mark.requirement("SRS-006")
@pytest.mark.parametrize("tool", sorted(LIST_TOOLS))
def test_lookalike_and_missing_references_are_dropped(fake, make, tool):
    """Fail closed: Patient/AB, absolute references and a missing reference are not Patient/A."""
    build = getattr(make, LIST_TOOLS[tool])
    fake.add(make.patient("A"))
    good = build("ok1", "A")
    prefix = build("x1", "AB")
    absolute = build("x2", "A")
    missing = build("x3", "A")
    key = "patient" if tool == "get_allergies" else "subject"
    absolute[key] = {"reference": "http://other.example/fhir/Patient/A"}
    del missing[key]
    fake.add(good, prefix, absolute, missing)
    fake.leak_other_patients = True
    _, env = fake.call(tool, {"patient_id": "A"})
    assert [i["reference"] for i in env["items"]] == [f"{RTYPE[tool]}/ok1"]
    assert env["total"] == 1
    assert env["excluded_other_patient"] == 3


@pytest.mark.requirement("SRS-006")
def test_no_foreign_resources_reports_zero_excluded(fake, make):
    """A clean answer has excluded_other_patient 0."""
    fake.add(make.patient("A"), make.observation("o1", "A"))
    _, env = fake.call("get_observations", {"patient_id": "A"})
    assert env["excluded_other_patient"] == 0
    assert env["total"] == 1


@pytest.mark.requirement("SRS-006")
def test_overview_never_returns_another_patient(fake, make):
    """If the server answers Patient?_id=A with patient B, B is not returned as A."""
    import httpx

    other = make.patient("B", family="Jones")
    fake.fail_with = lambda req: httpx.Response(
        200,
        json={
            "resourceType": "Bundle",
            "type": "searchset",
            "entry": [{"resource": other, "search": {"mode": "match"}}],
        },
    )
    _, env = fake.call("get_patient_overview", {"patient_id": "A"})
    assert all(i["reference"] != "Patient/B" for i in env["items"])
    assert env["items"] == []


@pytest.mark.requirement("SRS-006")
@pytest.mark.parametrize("tool", ["get_patient_overview", *sorted(LIST_TOOLS)])
def test_missing_patient_id_is_rejected_without_request(fake, tool):
    """No patient_id: error result and no request to the FHIR server."""
    is_error, _ = fake.call(tool, {})
    assert is_error
    assert fake.requests == []


@pytest.mark.requirement("SRS-006")
@pytest.mark.parametrize("tool", ["get_patient_overview", *sorted(LIST_TOOLS)])
@pytest.mark.parametrize("blank", ["", "  ", "\t"])
def test_blank_patient_id_is_invalid_argument_without_request(fake, tool, blank):
    """Empty and blank patient_id: invalid_argument, zero requests."""
    is_error, env = fake.call(tool, {"patient_id": blank})
    assert is_error
    assert env["status"] == "error"
    assert env["error"]["cause"] == "invalid_argument"
    assert env["items"] == []
    assert fake.requests == []
