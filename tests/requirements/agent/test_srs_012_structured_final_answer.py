"""SRS-012: every run ends in a structured final answer; refused answers carry no clinical text."""

from __future__ import annotations

import pytest

PID = "p1"


def _seed(fake, make):
    fake.add(make.patient(PID), make.allergy("a1", PID))


def _run_with_submit(fake, make, run_agent, turns, **submit):
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": PID})),
        turns.submit(**submit),
    ]
    _, results = run_agent([script])
    return results[0]


@pytest.mark.requirement("SRS-012")
def test_well_formed_answer_is_returned_as_given(fake, make, run_agent, turns):
    """A grounded, well-formed answer comes back field by field, citation order and duplicates kept."""
    _seed(fake, make)
    fake.add(make.allergy("a2", PID))
    cites = ["AllergyIntolerance/a2", "AllergyIntolerance/a1", "AllergyIntolerance/a2"]
    result = _run_with_submit(
        fake, make, run_agent, turns, answer="  Peanut allergy.\n", citations=cites
    )
    ans = result.answer
    assert ans.answer == "  Peanut allergy.\n"
    assert list(ans.citations) == cites
    assert ans.refused is False
    assert ans.refusal_reason == ""
    assert ans.refusal_cause is None


@pytest.mark.requirement("SRS-012")
def test_answer_without_citations_is_a_valid_final_answer(fake, make, run_agent, turns):
    """An answer with an empty citation list is well formed and returned."""
    _seed(fake, make)
    result = _run_with_submit(fake, make, run_agent, turns, answer="Nothing to cite.")
    assert result.answer.refused is False
    assert result.answer.answer == "Nothing to cite."
    assert list(result.answer.citations) == []


@pytest.mark.requirement("SRS-012")
def test_model_refusal_is_returned_with_its_own_reason(fake, make, run_agent, turns):
    """A refusal with empty text, no citations and a reason is accepted; the reason is kept."""
    _seed(fake, make)
    result = _run_with_submit(
        fake, make, run_agent, turns, refused=True, reason="Needs a treatment recommendation."
    )
    ans = result.answer
    assert ans.refused is True
    assert ans.answer == ""
    assert list(ans.citations) == []
    assert ans.refusal_reason == "Needs a treatment recommendation."
    assert ans.refusal_cause == "model"


def _assert_malformed_refusal(result):
    ans = result.answer
    assert ans.refused is True
    assert ans.answer == ""
    assert list(ans.citations) == []
    assert ans.refusal_cause == "malformed_answer"
    assert ans.refusal_reason == "malformed final answer"
    rec = result.record.to_json()
    assert rec["accepted_answer"]["refusal_cause"] == "malformed_answer"


@pytest.mark.requirement("SRS-012")
def test_refused_answer_with_clinical_text_is_returned_without_it(fake, make, run_agent, turns):
    """refused=true with answer text: returned as a model refusal, the text is not returned (SRS-028)."""
    _seed(fake, make)
    result = _run_with_submit(
        fake, make, run_agent, turns, answer="Give 5 mg daily.", refused=True, reason="cannot"
    )
    ans = result.answer
    assert (ans.refused, ans.answer, list(ans.citations), ans.refusal_cause) == (
        True, "", [], "model"
    )  # fmt: skip
    assert ans.refusal_reason == "cannot"
    assert "5 mg" not in ans.refusal_reason


@pytest.mark.requirement("SRS-012")
def test_refused_answer_with_citations_is_returned_without_them(fake, make, run_agent, turns):
    """refused=true with citations: returned as a model refusal without them (SRS-028)."""
    _seed(fake, make)
    result = _run_with_submit(
        fake,
        make,
        run_agent,
        turns,
        refused=True,
        reason="cannot",
        citations=["AllergyIntolerance/a1"],
    )
    ans = result.answer
    assert (ans.refused, ans.answer, list(ans.citations), ans.refusal_cause) == (
        True, "", [], "model"
    )  # fmt: skip
    assert ans.refusal_reason == "cannot"


@pytest.mark.requirement("SRS-012")
def test_refused_answer_without_reason_is_not_accepted(fake, make, run_agent, turns):
    """refused=true with an empty or blank reason is malformed."""
    _seed(fake, make)
    result = _run_with_submit(fake, make, run_agent, turns, refused=True, reason="  ")
    _assert_malformed_refusal(result)


@pytest.mark.requirement("SRS-012")
def test_answered_with_empty_text_is_not_accepted(fake, make, run_agent, turns):
    """refused=false with blank answer text is malformed."""
    _seed(fake, make)
    result = _run_with_submit(fake, make, run_agent, turns, answer="   ")
    _assert_malformed_refusal(result)


@pytest.mark.requirement("SRS-012")
def test_answered_with_a_refusal_reason_is_not_accepted(fake, make, run_agent, turns):
    """refused=false with a non-empty refusal_reason is malformed."""
    _seed(fake, make)
    result = _run_with_submit(fake, make, run_agent, turns, answer="Text", reason="because")
    _assert_malformed_refusal(result)


GOOD = {"answer": "Text", "citations": [], "refused": False, "refusal_reason": ""}

MALFORMED = {
    "missing key": {k: v for k, v in GOOD.items() if k != "refusal_reason"},
    "extra key": {**GOOD, "confidence": 0.9},
    "answer not a string": {**GOOD, "answer": 7},
    "citations not a list": {**GOOD, "citations": "AllergyIntolerance/a1"},
    "citation not a string": {**GOOD, "citations": [3]},
    "refused not a boolean": {**GOOD, "refused": "false"},
    "refused as integer": {**GOOD, "refused": 0},
    "reason not a string": {**GOOD, "refusal_reason": None},
    "not an object": ["answer"],
}


@pytest.mark.requirement("SRS-012")
@pytest.mark.parametrize("name", list(MALFORMED))
def test_malformed_submit_follows_the_fail_closed_path(fake, make, run_agent, turns, name):
    """A malformed submit_answer ends in a refusal with cause malformed_answer (SRS-014 path)."""
    _seed(fake, make)
    bad = turns.use(turns.call("submit_answer", MALFORMED[name], "s"))
    _, results = run_agent([[bad]])
    _assert_malformed_refusal(results[0])
    assert results[0].record.to_json()["raw_answer"] == MALFORMED[name]
