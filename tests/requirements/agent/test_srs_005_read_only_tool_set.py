"""SRS-005 (revised, eight tools): exact tool list; only GET requests; check_interaction sends none."""

from __future__ import annotations

import httpx
import pytest

EIGHT = {
    "search_patients",
    "get_patient_overview",
    "get_medications",
    "get_observations",
    "get_conditions",
    "get_allergies",
    "get_encounters",
    "check_interaction",
}
PID = "p1"

# (tool, arguments) with valid values
VALID = [
    ("search_patients", {"name": "Smith"}),
    ("search_patients", {"birth_date": "1970-01-02"}),
    ("get_patient_overview", {"patient_id": PID}),
    ("get_medications", {"patient_id": PID}),
    ("get_medications", {"patient_id": PID, "status": "active"}),
    ("get_observations", {"patient_id": PID}),
    (
        "get_observations",
        {
            "patient_id": PID,
            "code": "http://loinc.org|4548-4",
            "category": "laboratory",
            "date_from": "2019-01-01",
            "date_to": "2021-01-01",
        },
    ),
    ("get_conditions", {"patient_id": PID, "clinical_status": "active"}),
    ("get_allergies", {"patient_id": PID}),
    ("get_encounters", {"patient_id": PID, "date_from": "2020-01-01"}),
]

# check_interaction never touches the FHIR server (SRS-016): tested apart from the lists above.
INTERACTION_VALID = [
    {"drug_a": "warfarin", "drug_b": "aspirin"},
    {"drug_a": "11289", "drug_b": "no such drug"},
]
INTERACTION_INVALID = [
    {},
    {"drug_a": "warfarin"},
    {"drug_a": "", "drug_b": "aspirin"},
    {"drug_a": "   ", "drug_b": "aspirin"},
    {"drug_a": "x" * 201, "drug_b": "aspirin"},
    {"drug_a": 5, "drug_b": "aspirin"},
]

INVALID = [
    ("search_patients", {}),
    ("search_patients", {"birth_date": "1970-13-45"}),
    ("get_patient_overview", {"patient_id": ""}),
    ("get_patient_overview", {"patient_id": "no such;DROP"}),
    ("get_patient_overview", {"patient_id": "unknown-patient"}),
    ("get_medications", {"patient_id": PID, "status": "bogus"}),
    ("get_observations", {"patient_id": PID, "date_from": "not-a-date"}),
    ("get_observations", {"patient_id": PID, "category": "nonsense"}),
    ("get_observations", {"patient_id": PID, "date_from": "2021-01-01", "date_to": "2020-01-01"}),
    ("get_conditions", {"patient_id": "  "}),
    ("get_conditions", {"patient_id": PID, "clinical_status": "bogus"}),
    ("get_allergies", {}),
    ("get_encounters", {"patient_id": "unknown-patient", "date_to": "2020-02-30"}),
    ("get_encounters", {"patient_id": "unknown-patient"}),
]


def _seed(fake, make):
    fake.add(make.patient(PID))


@pytest.mark.requirement("SRS-005")
def test_tool_list_is_exactly_the_eight_names(fake):
    """The server lists the eight tools of the statement, no more, no fewer."""
    names = fake.tool_names()
    assert len(names) == 8
    assert set(names) == EIGHT


@pytest.mark.requirement("SRS-005")
@pytest.mark.parametrize("args", INTERACTION_VALID + INTERACTION_INVALID)
def test_check_interaction_sends_no_request_to_the_fhir_server(fake, make, args):
    """check_interaction, valid or invalid arguments, makes zero requests to the FHIR server."""
    _seed(fake, make)
    fake.call("check_interaction", args)
    assert fake.requests == []


@pytest.mark.requirement("SRS-005")
@pytest.mark.parametrize(("tool", "args"), VALID)
def test_valid_calls_send_only_get(fake, make, tool, args):
    """Valid arguments: at least one request is made and every request is a GET."""
    _seed(fake, make)
    fake.call(tool, args)
    assert fake.requests, "tool made no request at all"
    assert fake.methods == {"GET"}


@pytest.mark.requirement("SRS-005")
@pytest.mark.parametrize(("tool", "args"), INVALID)
def test_invalid_calls_send_only_get(fake, make, tool, args):
    """Invalid arguments and unknown patient: whatever is sent is a GET."""
    _seed(fake, make)
    fake.call(tool, args)
    assert fake.methods <= {"GET"}


@pytest.mark.requirement("SRS-005")
@pytest.mark.parametrize(("tool", "args"), VALID)
def test_failing_server_still_only_get(fake, make, tool, args):
    """With the server answering 500 (no retry by write, no fallback) only GET is sent."""
    _seed(fake, make)
    fake.fail_with = lambda req: httpx.Response(500, text="boom")
    fake.call(tool, args)
    assert fake.methods <= {"GET"}
