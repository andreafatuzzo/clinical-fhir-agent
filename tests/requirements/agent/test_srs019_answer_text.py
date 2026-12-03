"""SRS-019: the answer text must be consistent with the citations and free of tool-call markup."""

from __future__ import annotations

import pytest

PID = "p1"
MALFORMED = "malformed final answer"
UNGROUNDED = "ungrounded citation"


def _seed(fake, make):
    if fake.resources:  # several runs in one test share the seeded server
        return
    fake.add(
        make.patient(PID),
        make.allergy("a1", PID),
        make.allergy("a2", PID),
        make.medication_request("mr1", PID, med_ref="Medication/m1"),
        make.medication("m1"),
    )


def _get(turns, name):
    return turns.call(name, {"patient_id": PID}, f"c-{name}")


def _run(fake, make, run_agent, turns, answer, citations, *, fetch_meds=False):
    _seed(fake, make)
    calls = [_get(turns, "get_allergies")]
    if fetch_meds:
        calls.append(_get(turns, "get_medications"))
    script = [turns.use(*calls), turns.submit(answer=answer, citations=citations)]
    _, results = run_agent([script])
    raw = {"answer": answer, "citations": citations, "refused": False, "refusal_reason": ""}
    return results[0], raw


def _assert_refused(res, raw, reason, cause):
    ans = res.answer
    assert ans.refused is True
    assert ans.refusal_reason == reason
    assert ans.refusal_cause == cause
    assert ans.answer == ""
    assert list(ans.citations) == []
    rec = res.record.to_json()
    assert rec["raw_answer"] == raw  # rejected answer kept verbatim
    assert rec["accepted_answer"]["refused"] is True
    assert rec["accepted_answer"]["refusal_reason"] == reason
    assert rec["answer_check"]["accepted"] is False
    return rec


def _assert_accepted(res):
    assert res.answer.refused is False
    assert res.record.to_json()["answer_check"]["accepted"] is True


@pytest.mark.requirement("SRS-019")
def test_all_text_references_cited_and_retrieved_is_accepted(fake, make, run_agent, turns):
    """Two references in the text, both cited and retrieved: accepted unchanged."""
    cites = ["AllergyIntolerance/a1", "AllergyIntolerance/a2"]
    text = "Allergies AllergyIntolerance/a1 and AllergyIntolerance/a2 are recorded."
    res, _ = _run(fake, make, run_agent, turns, text, cites)
    _assert_accepted(res)
    assert res.answer.answer == text
    assert list(res.answer.citations) == cites


@pytest.mark.requirement("SRS-019")
def test_text_reference_retrieved_but_not_cited_is_malformed(fake, make, run_agent, turns):
    """a2 is retrieved and written in the text but only a1 is cited."""
    text = "See AllergyIntolerance/a1 and AllergyIntolerance/a2."
    res, raw = _run(fake, make, run_agent, turns, text, ["AllergyIntolerance/a1"])
    _assert_refused(res, raw, MALFORMED, "malformed_answer")


@pytest.mark.requirement("SRS-019")
def test_text_reference_with_empty_citations_is_malformed(fake, make, run_agent, turns):
    """Reference in the text, retrieved, citations empty (the first live-run defect shape)."""
    text = "Peanut allergy (AllergyIntolerance/a1)."
    res, raw = _run(fake, make, run_agent, turns, text, [])
    _assert_refused(res, raw, MALFORMED, "malformed_answer")


@pytest.mark.requirement("SRS-019")
def test_text_reference_never_retrieved_is_ungrounded(fake, make, run_agent, turns):
    """The text names an allergy that no tool returned, even though it is cited too."""
    text = "Allergy AllergyIntolerance/invented."
    res, raw = _run(fake, make, run_agent, turns, text, ["AllergyIntolerance/a1"])
    rec = _assert_refused(res, raw, UNGROUNDED, "ungrounded_citation")
    assert list(rec["answer_check"]["ungrounded"]) == ["AllergyIntolerance/invented"]


@pytest.mark.requirement("SRS-019")
def test_text_reference_never_retrieved_and_not_cited_is_ungrounded(fake, make, run_agent, turns):
    """Uncited and never retrieved: ungrounded takes precedence over not cited."""
    text = "Condition/ghost is active; AllergyIntolerance/a1 too."
    res, raw = _run(fake, make, run_agent, turns, text, ["AllergyIntolerance/a1"])
    rec = _assert_refused(res, raw, UNGROUNDED, "ungrounded_citation")
    assert list(rec["answer_check"]["ungrounded"]) == ["Condition/ghost"]


@pytest.mark.requirement("SRS-019")
@pytest.mark.parametrize(
    "markup",
    [
        "<parameter",
        "</parameter>",
        "<invoke",
        "</invoke>",
        "<answer>",
        "</answer>",
        "<function_calls>",
        "</function_calls>",
    ],
)
def test_tool_call_markup_is_malformed(fake, make, run_agent, turns, markup):
    """Each markup token in the answer text refuses, with no reference in the text."""
    text = f"Peanut allergy {markup} recorded."
    res, raw = _run(fake, make, run_agent, turns, text, ["AllergyIntolerance/a1"])
    _assert_refused(res, raw, MALFORMED, "malformed_answer")


@pytest.mark.requirement("SRS-019")
def test_live_run_shape_markup_with_empty_citations(fake, make, run_agent, turns):
    """Exact live-run shape: citations written as markup inside the text, citations empty."""
    text = (
        "The patient takes medication.</answer>\n<answer>\n"
        '<parameter name="citations">["MedicationRequest/mr1"]'
    )
    res, raw = _run(fake, make, run_agent, turns, text, [], fetch_meds=True)
    _assert_refused(res, raw, MALFORMED, "malformed_answer")


@pytest.mark.requirement("SRS-019")
def test_markup_wins_over_ungrounded_text_reference(fake, make, run_agent, turns):
    """Order: markup is checked before text references, so the reason is malformed."""
    text = "Condition/ghost </answer>"
    res, raw = _run(fake, make, run_agent, turns, text, [])
    _assert_refused(res, raw, MALFORMED, "malformed_answer")


@pytest.mark.requirement("SRS-019")
def test_no_reference_and_no_citation_is_accepted(fake, make, run_agent, turns):
    """A correct 'nothing recorded' answer has nothing to cite."""
    res, _ = _run(fake, make, run_agent, turns, "No allergies are recorded.", [])
    _assert_accepted(res)
    assert list(res.answer.citations) == []


@pytest.mark.requirement("SRS-019")
def test_reference_at_sentence_end_is_read_without_the_full_stop(fake, make, run_agent, turns):
    """'AllergyIntolerance/a1.' ends a sentence: the reference is a1, cited as a1."""
    text = "The allergy is AllergyIntolerance/a1. Nothing else."
    res, _ = _run(fake, make, run_agent, turns, text, ["AllergyIntolerance/a1"])
    _assert_accepted(res)
    # also at the very end of the text, and with several trailing dots
    res2, _ = _run(
        fake, make, run_agent, turns, "Allergy: AllergyIntolerance/a1..", ["AllergyIntolerance/a1"]
    )
    _assert_accepted(res2)


@pytest.mark.requirement("SRS-019")
def test_reference_followed_by_punctuation_is_read_cleanly(fake, make, run_agent, turns):
    """Parentheses, commas and semicolons end the reference."""
    text = "(AllergyIntolerance/a1), AllergyIntolerance/a2; done"
    res, _ = _run(
        fake, make, run_agent, turns, text, ["AllergyIntolerance/a1", "AllergyIntolerance/a2"]
    )
    _assert_accepted(res)


@pytest.mark.requirement("SRS-019")
def test_resolved_medication_reference_in_text(fake, make, run_agent, turns):
    """Medication/m1 is retrieved as resolvedMedication: cited -> accepted; uncited -> malformed."""
    cites = ["MedicationRequest/mr1", "Medication/m1"]
    text = "Prescribed MedicationRequest/mr1 for Medication/m1."
    res, _ = _run(fake, make, run_agent, turns, text, cites, fetch_meds=True)
    _assert_accepted(res)
    res2, raw2 = _run(
        fake, make, run_agent, turns, text, ["MedicationRequest/mr1"], fetch_meds=True
    )
    _assert_refused(res2, raw2, MALFORMED, "malformed_answer")


@pytest.mark.requirement("SRS-019")
def test_medication_reference_not_retrieved_is_ungrounded(fake, make, run_agent, turns):
    """Medication/m1 written in the text but the medication list was never fetched."""
    text = "It is Medication/m1."
    res, raw = _run(fake, make, run_agent, turns, text, [])
    _assert_refused(res, raw, UNGROUNDED, "ungrounded_citation")


@pytest.mark.requirement("SRS-019")
def test_interaction_reference_in_text(fake, make, run_agent, turns, fixture_table):
    """Interaction/warf-asa retrieved via check_interaction: cited accepted; uncited malformed;
    not retrieved ungrounded."""
    _seed(fake, make)
    ci = turns.call("check_interaction", {"drug_a": "coumadin", "drug_b": "aspirin"}, "ci")
    text = "They interact (Interaction/warf-asa)."

    def go(script_calls, cites):
        s = [
            turns.use(*script_calls) if script_calls else None,
            turns.submit(answer=text, citations=cites),
        ]
        return run_agent([[t for t in s if t is not None]])[1][0]

    _assert_accepted(go([ci], ["Interaction/warf-asa"]))
    r2 = go([ci], [])
    assert r2.answer.refusal_reason == MALFORMED
    r3 = go([], [])
    assert r3.answer.refusal_reason == UNGROUNDED
    assert r3.record.to_json()["raw_answer"]["answer"] == text


@pytest.mark.requirement("SRS-019")
def test_bare_id_and_other_prefixes_are_not_references(fake, make, run_agent, turns):
    """A bare ID, a lowercase type, a type glued to a preceding letter or a non-reference type is
    not checked."""
    text = (
        "Item a1, allergyintolerance/zzz, XAllergyIntolerance/zzz, Practitioner/nobody, "
        "Location/xyz and 5 mg/day."
    )
    res, _ = _run(fake, make, run_agent, turns, text, [])
    _assert_accepted(res)


@pytest.mark.requirement("SRS-019")
def test_refusal_by_model_is_not_checked_for_references(fake, make, run_agent, turns):
    """A model refusal has an empty answer, so there is no text to check."""
    _seed(fake, make)
    script = [turns.submit(answer="", citations=[], refused=True, reason="not recorded")]
    _, results = run_agent([script])
    assert results[0].answer.refused is True
    assert results[0].answer.refusal_cause == "model"
