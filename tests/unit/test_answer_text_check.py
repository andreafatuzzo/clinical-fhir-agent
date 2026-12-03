"""Unit tests of the answer-text rules of check_answer (SRS-019 behaviour, no requirement tests)."""

from __future__ import annotations

import pytest

from fhir_agent.agent.answer import RefusalCause, check_answer, text_references
from fhir_agent.tools import REFERENCE_TYPES

RETRIEVED = frozenset({"MedicationRequest/x", "Observation/o-1", "Interaction/i1"})


def _raw(answer: str, citations: list[str]) -> dict[str, object]:
    return {"answer": answer, "citations": citations, "refused": False, "refusal_reason": ""}


def test_reference_types_include_extras() -> None:
    assert {"Patient", "MedicationRequest", "Medication", "Interaction"} <= REFERENCE_TYPES


def test_live_run_markup_case() -> None:
    text = 'Aspirin.</answer>\n<answer>\n<parameter name="citations">["MedicationRequest/x"]'
    res = check_answer(_raw(text, []), RETRIEVED)
    assert not res.accepted
    assert res.final.refusal_cause is RefusalCause.MALFORMED_ANSWER
    assert res.detail == "tool-call markup in the answer text"


def test_cited_and_retrieved_text_reference_accepted() -> None:
    res = check_answer(
        _raw("Taking aspirin (MedicationRequest/x).", ["MedicationRequest/x"]), RETRIEVED
    )
    assert res.accepted


@pytest.mark.parametrize("suffix", [".", ",", ")", ";"])
def test_reference_boundary_suffix(suffix: str) -> None:
    res = check_answer(
        _raw(f"See MedicationRequest/x{suffix} ok", ["MedicationRequest/x"]), RETRIEVED
    )
    assert res.accepted


def test_retrieved_not_cited() -> None:
    res = check_answer(_raw("See MedicationRequest/x.", []), RETRIEVED)
    assert not res.accepted
    assert res.final.refusal_cause is RefusalCause.MALFORMED_ANSWER
    assert res.detail == "reference in the answer text is not cited"


def test_not_retrieved_listed_in_order_without_duplicates() -> None:
    text = "Observation/b, Observation/a, Observation/b and MedicationRequest/x"
    res = check_answer(_raw(text, ["MedicationRequest/x"]), RETRIEVED)
    assert res.final.refusal_cause is RefusalCause.UNGROUNDED_CITATION
    assert res.ungrounded == ("Observation/b", "Observation/a")


def test_type_inside_word_is_not_a_reference() -> None:
    assert text_references("XPatient/abc and 1Patient/abc") == ()
    assert check_answer(_raw("Seen in XPatient/abc.", []), RETRIEVED).accepted


def test_bare_id_not_checked() -> None:
    assert check_answer(_raw("The request x was active.", []), RETRIEVED).accepted


def test_unknown_type_not_a_reference() -> None:
    res = check_answer(_raw("Avoid combining TCAs/MAOIs.", []), RETRIEVED)
    assert res.accepted


def test_nothing_recorded_accepted() -> None:
    assert check_answer(_raw("No medication is recorded for this patient.", []), RETRIEVED).accepted


def test_citation_rule_precedes_text_rule() -> None:
    res = check_answer(_raw("See Observation/zzz.", ["Observation/q"]), RETRIEVED)
    assert res.ungrounded == ("Observation/q",)


def test_markup_precedes_citations() -> None:
    res = check_answer(_raw("<invoke>", ["Observation/q"]), RETRIEVED)
    assert res.final.refusal_cause is RefusalCause.MALFORMED_ANSWER
