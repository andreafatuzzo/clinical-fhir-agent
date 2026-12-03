"""SRS-005: exactly seven tools; every request sent to the FHIR server is a GET."""

from __future__ import annotations

import httpx
import pytest

SEVEN = {
    "search_patients",
    "get_patient_overview",
    "get_medications",
    "get_observations",
    "get_conditions",
    "get_allergies",
    "get_encounters",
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
def test_tool_list_is_exactly_the_seven_names(fake):
    """The server lists the seven tools of the statement, no more, no fewer."""
    names = fake.tool_names()
    assert len(names) == 7
    assert set(names) == SEVEN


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
