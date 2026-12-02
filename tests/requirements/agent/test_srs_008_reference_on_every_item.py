"""SRS-008: every item carries <ResourceType>/<id> of a resource the server returned."""

from __future__ import annotations

import pytest

CASES = [
    ("search_patients", {"name": "Smith"}, "Patient"),
    ("get_patient_overview", {"patient_id": "A"}, "Patient"),
    ("get_medications", {"patient_id": "A"}, "MedicationRequest"),
    ("get_observations", {"patient_id": "A"}, "Observation"),
    ("get_conditions", {"patient_id": "A"}, "Condition"),
    ("get_allergies", {"patient_id": "A"}, "AllergyIntolerance"),
    ("get_encounters", {"patient_id": "A"}, "Encounter"),
]


@pytest.mark.requirement("SRS-008")
@pytest.mark.parametrize(("tool", "args", "rtype"), CASES)
def test_every_item_reference_matches_a_returned_resource(fake, make, tool, args, rtype):
    """Items' reference == '<resourceType>/<id>' of resources the fake returned, and id agrees."""
    fake.add(make.patient("A"), make.patient("A2"))
    fake.add(make.medication("m1"))
    fake.add(
        make.medication_request("mr1", "A", "Medication/m1"), make.medication_request("mr2", "A")
    )
    fake.add(make.observation("o1", "A"), make.observation("o2", "A", "2021-01-01T00:00:00+00:00"))
    fake.add(make.condition("c1", "A"), make.allergy("al1", "A"), make.encounter("e1", "A"))
    is_error, env = fake.call(tool, args)
    assert not is_error
    assert env["items"], "fixture should produce items"
    returned = {f"{r['resourceType']}/{r['id']}": r for r in fake.returned}
    for item in env["items"]:
        assert item["reference"] in returned
        assert returned[item["reference"]]["resourceType"] == rtype
        assert item["reference"] == f"{rtype}/{item['id']}"
    assert len({i["reference"] for i in env["items"]}) == len(env["items"])


@pytest.mark.requirement("SRS-008")
def test_resolved_medication_reference_is_the_included_medication(fake, make):
    """medicationReference: resolvedMedication.reference equals the included Medication."""
    fake.add(make.patient("A"), make.medication("m1"), make.medication("m9"))
    fake.add(make.medication_request("mr1", "A", "Medication/m1"))
    _, env = fake.call("get_medications", {"patient_id": "A"})
    (item,) = env["items"]
    assert item["reference"] == "MedicationRequest/mr1"
    assert item["resolvedMedication"]["reference"] == "Medication/m1"
    assert item["resolvedMedication"]["code"] == make.medication("m1")["code"]
