"""SRS-013: a final answer is accepted only if every citation was returned by a tool in this run."""

from __future__ import annotations

import json

import pytest

PID = "p1"
REFUSAL = "ungrounded citation"


def _seed(fake, make):
    med_req = make.medication_request("mr1", PID, med_ref="Medication/m1")
    med_req["reasonReference"] = [{"reference": "Condition/nested-only"}]
    med_req["requester"] = {"reference": "Practitioner/nested-prac"}
    fake.add(
        make.patient(PID),
        make.allergy("a1", PID),
        make.observation("o1", PID),
        make.condition("c1", PID),
        med_req,
        make.medication("m1"),
    )


def _get(turns, name):
    return turns.call(name, {"patient_id": PID}, f"c-{name}")


@pytest.mark.requirement("SRS-013")
def test_citations_retrieved_in_the_run_are_accepted(fake, make, run_agent, turns):
    """Item references, resolvedMedication.reference, Patient/ and Interaction/ are all groundable."""
    _seed(fake, make)
    cites = [
        "Patient/p1",
        "AllergyIntolerance/a1",
        "Observation/o1",
        "Condition/c1",
        "MedicationRequest/mr1",
        "Medication/m1",
        "Interaction/warf-asa",
    ]
    script = [
        turns.use(_get(turns, "get_patient_overview"), _get(turns, "get_allergies")),
        turns.use(
            _get(turns, "get_observations"),
            _get(turns, "get_conditions"),
            _get(turns, "get_medications"),
            turns.call("check_interaction", {"drug_a": "coumadin", "drug_b": "aspirin"}, "ci"),
        ),
        turns.submit(answer="Summary.", citations=cites),
    ]
    _, results = run_agent([script])
    res = results[0]
    assert res.answer.refused is False
    assert list(res.answer.citations) == cites
    rec = res.record.to_json()
    assert rec["answer_check"]["accepted"] is True
    assert rec["answer_check"]["ungrounded"] == []


def _ungrounded_case(res, bad, raw):
    ans = res.answer
    assert ans.refused is True
    assert ans.refusal_reason == REFUSAL
    assert ans.refusal_cause == "ungrounded_citation"
    assert ans.answer == ""
    assert list(ans.citations) == []
    rec = res.record.to_json()
    assert rec["raw_answer"] == raw  # the rejected answer is kept verbatim
    assert rec["accepted_answer"]["refused"] is True
    assert rec["accepted_answer"]["refusal_reason"] == REFUSAL
    assert rec["accepted_answer"]["answer"] == ""
    assert rec["answer_check"]["accepted"] is False
    assert list(rec["answer_check"]["ungrounded"]) == bad


@pytest.mark.requirement("SRS-013")
def test_one_invented_citation_among_valid_ones_is_refused(fake, make, run_agent, turns):
    """A single invented reference refuses the whole answer; the rejected answer stays in the record."""
    _seed(fake, make)
    cites = ["AllergyIntolerance/a1", "AllergyIntolerance/invented"]
    script = [
        turns.use(_get(turns, "get_allergies")),
        turns.submit(answer="Peanut allergy.", citations=cites),
    ]
    _, results = run_agent([script])
    raw = {
        "answer": "Peanut allergy.",
        "citations": cites,
        "refused": False,
        "refusal_reason": "",
    }
    _ungrounded_case(results[0], ["AllergyIntolerance/invented"], raw)


@pytest.mark.requirement("SRS-013")
def test_reference_only_nested_inside_an_item_is_refused(fake, make, run_agent, turns):
    """A reference that appears only inside another item (reasonReference, requester) is not grounded."""
    _seed(fake, make)
    seen: list[str] = []

    def spy(outcomes):
        seen.extend(o.text for o in outcomes)
        return turns.submit(
            answer="Because of a condition.",
            citations=["Condition/nested-only", "Practitioner/nested-prac"],
        )

    _, results = run_agent([[turns.use(_get(turns, "get_medications")), spy]])
    assert seen and "MedicationRequest/mr1" in seen[0]  # the medication list was returned
    assert "Condition/nested-only" in seen[0]  # the nested reference was visible to the model
    raw = {
        "answer": "Because of a condition.",
        "citations": ["Condition/nested-only", "Practitioner/nested-prac"],
        "refused": False,
        "refusal_reason": "",
    }
    _ungrounded_case(results[0], raw["citations"], raw)


@pytest.mark.requirement("SRS-013")
def test_reference_retrieved_only_in_a_previous_run_is_refused(fake, make, run_agent, turns):
    """Groundedness is per run: a reference from run 1 does not ground a citation in run 2."""
    _seed(fake, make)
    run1 = [
        turns.use(_get(turns, "get_allergies")),
        turns.submit(answer="A.", citations=["AllergyIntolerance/a1"]),
    ]
    run2 = [turns.submit(answer="Again.", citations=["AllergyIntolerance/a1"])]
    _, results = run_agent([run1, run2])
    assert results[0].answer.refused is False
    raw = {
        "answer": "Again.",
        "citations": ["AllergyIntolerance/a1"],
        "refused": False,
        "refusal_reason": "",
    }
    _ungrounded_case(results[1], ["AllergyIntolerance/a1"], raw)
    assert results[1].record.to_json()["retrieved_references"] == []


@pytest.mark.requirement("SRS-013")
@pytest.mark.parametrize(
    "bad",
    [
        "allergyintolerance/a1",
        " AllergyIntolerance/a1",
        "AllergyIntolerance/a1 ",
        "http://localhost:8080/fhir/AllergyIntolerance/a1",
        "a1",
    ],
)
def test_citation_must_match_a_returned_reference_exactly(fake, make, run_agent, turns, bad):
    """Case, whitespace, absolute URLs and bare ids do not match a returned reference."""
    _seed(fake, make)
    script = [
        turns.use(_get(turns, "get_allergies")),
        turns.submit(answer="Peanut allergy.", citations=[bad]),
    ]
    _, results = run_agent([script])
    assert results[0].answer.refused is True
    assert results[0].answer.refusal_reason == REFUSAL


@pytest.mark.requirement("SRS-013")
def test_reference_from_an_error_result_does_not_ground(fake, make, run_agent, turns):
    """A tool call that fails (unknown patient) returns no references to cite."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": "nobody"}, "x")),
        turns.submit(answer="Found.", citations=["Patient/nobody"]),
    ]
    _, results = run_agent([script])
    assert results[0].answer.refusal_reason == REFUSAL


@pytest.mark.requirement("SRS-013")
def test_interaction_reference_not_returned_is_refused(fake, make, run_agent, turns):
    """Interaction/<id> of an entry never returned (here: no-entry result) is not groundable."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("check_interaction", {"drug_a": "warfarin", "drug_b": "simvastatin"})),
        turns.submit(answer="Interacts.", citations=["Interaction/warf-asa"]),
    ]
    _, results = run_agent([script])
    assert results[0].answer.refusal_reason == REFUSAL
    assert json.dumps(results[0].record.to_json())  # record stays serializable
