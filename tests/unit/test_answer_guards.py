"""Unit tests: check_answer rule by rule, references_in_result, PatientBinding."""

from __future__ import annotations

import json
from typing import Any

import pytest

from fhir_agent.agent.answer import (
    REFUSAL_REASONS,
    SUBMIT_ANSWER,
    FinalAnswer,
    RefusalCause,
    check_answer,
    refusal,
)
from fhir_agent.agent.guards import UNSCOPED_TOOLS, PatientBinding, references_in_result

GOOD: dict[str, Any] = {
    "answer": "Takes drug X.",
    "citations": ["MedicationRequest/m1", "MedicationRequest/m1"],
    "refused": False,
    "refusal_reason": "",
}
REFUSED: dict[str, Any] = {
    "answer": "",
    "citations": [],
    "refused": True,
    "refusal_reason": "data missing",
}
RETRIEVED = frozenset({"MedicationRequest/m1"})


def test_good_answer_returned_as_given() -> None:
    check = check_answer(GOOD, RETRIEVED)
    assert check.accepted and check.final.refusal_cause is None
    assert check.final.answer == "Takes drug X."
    assert check.final.citations == ("MedicationRequest/m1", "MedicationRequest/m1")
    assert list(check.final.to_json()) == [
        "answer",
        "citations",
        "refused",
        "refusal_reason",
        "refusal_cause",
    ]


def test_model_refusal_keeps_its_reason() -> None:
    check = check_answer(REFUSED, frozenset())
    assert check.accepted and check.final.refusal_cause is RefusalCause.MODEL
    assert check.final.refusal_reason == "data missing"


@pytest.mark.parametrize(
    "mutation",
    [
        {"answer": 3},
        {"citations": "x"},
        {"citations": [1]},
        {"refused": "no"},
        {"refusal_reason": None},
        {"answer": "  "},
        {"refusal_reason": "why"},
        {"refused": True},  # answer and citations present
    ],
)
def test_malformed_rules(mutation: dict[str, Any]) -> None:
    check = check_answer({**GOOD, **mutation}, RETRIEVED)
    assert not check.accepted
    assert check.final.refusal_cause is RefusalCause.MALFORMED_ANSWER
    assert check.detail


@pytest.mark.parametrize(
    "mutation",
    [{"refusal_reason": " "}, {"refusal_reason": "", "answer": "x", "citations": ["a"]}],
)
def test_malformed_refusals(mutation: dict[str, Any]) -> None:
    check = check_answer({**REFUSED, **mutation}, RETRIEVED)
    assert not check.accepted
    assert check.final.refusal_cause is RefusalCause.MALFORMED_ANSWER


@pytest.mark.parametrize(
    ("mutation", "discarded", "detail"),
    [
        ({"answer": "x"}, ("answer",), "extra content discarded: answer"),
        ({"citations": ["a"]}, ("citations",), "extra content discarded: citations"),
        (
            {"answer": "x", "citations": ["a"]},
            ("answer", "citations"),
            "extra content discarded: answer, citations",
        ),
        ({"answer": "  "}, (), ""),
        ({}, (), ""),
    ],
)
def test_refusal_with_extra_content_srs_028(
    mutation: dict[str, Any], discarded: tuple[str, ...], detail: str
) -> None:
    """SRS-028: text and citations of a refusal are dropped, the model's reason is kept."""
    check = check_answer({**REFUSED, **mutation}, RETRIEVED)
    assert check.accepted
    assert check.final == FinalAnswer("", (), True, "data missing", RefusalCause.MODEL)
    assert check.discarded == discarded
    assert check.detail == detail


def test_missing_extra_key_and_non_object() -> None:
    without = {k: v for k, v in GOOD.items() if k != "answer"}
    for raw in (without, {**GOOD, "extra": 1}, [], None, "text"):
        assert check_answer(raw, RETRIEVED).final.refusal_cause is RefusalCause.MALFORMED_ANSWER


def test_ungrounded_citation() -> None:
    raw = {**GOOD, "citations": ["MedicationRequest/m1", "Condition/c9", "Patient/x"]}
    check = check_answer(raw, RETRIEVED)
    assert not check.accepted
    assert check.ungrounded == ("Condition/c9", "Patient/x")
    assert check.final.refusal_reason == "ungrounded citation"
    assert check.final.answer == "" and check.final.citations == ()


def test_grounding_is_exact_string_equality() -> None:
    for ref in ("medicationrequest/m1", " MedicationRequest/m1", "MedicationRequest/m1 "):
        assert not check_answer({**GOOD, "citations": [ref]}, RETRIEVED).accepted


def test_answer_without_citations_passes_grounding() -> None:
    assert check_answer({**GOOD, "citations": []}, frozenset()).accepted


def test_refusal_texts_exact() -> None:
    assert set(REFUSAL_REASONS) == set(RefusalCause) - {RefusalCause.MODEL}
    final = refusal(RefusalCause.TOOL_CALL_LIMIT)
    assert (final.answer, final.citations, final.refused) == ("", (), True)
    assert final.refusal_reason == "tool call limit reached"
    assert REFUSAL_REASONS[RefusalCause.TOOL_TRANSPORT] == "tool server failure"


def test_submit_answer_spec_is_strict_with_four_required_keys() -> None:
    assert SUBMIT_ANSWER.strict
    schema = SUBMIT_ANSWER.input_schema
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"]) == set(GOOD)
    assert all(p.get("description") for p in schema["properties"].values())


def _env(items: list[Any], status: str = "ok") -> str:
    return json.dumps({"status": status, "items": items})


def test_references_in_result() -> None:
    text = _env(
        [
            {
                "reference": "MedicationRequest/m1",
                "resolvedMedication": {"reference": "Medication/a"},
            },
            {"reference": "Interaction/i1", "reasonReference": {"reference": "Condition/hidden"}},
            {"id": "no-reference"},
            "not an object",
        ]
    )
    assert references_in_result(text) == {
        "MedicationRequest/m1",
        "Medication/a",
        "Interaction/i1",
    }


@pytest.mark.parametrize(
    "text",
    ["not json", "[]", _env([{"reference": "X/1"}], status="error"), '{"status":"ok"}', ""],
)
def test_references_ignore_unusable_results(text: str) -> None:
    assert references_in_result(text) == frozenset()


def test_binding_binds_on_first_scoped_call_and_normalizes() -> None:
    binding = PatientBinding()
    assert binding.check("get_medications", {"patient_id": "Patient/abc"}) is None
    assert binding.bound == "abc"
    assert binding.check("get_allergies", {"patient_id": "abc"}) is None
    detail = binding.check("get_allergies", {"patient_id": "other"})
    assert detail is not None and "abc" in detail
    assert binding.bound == "abc"


def test_binding_unscoped_and_invalid_ids() -> None:
    binding = PatientBinding()
    assert {"search_patients", "check_interaction", "submit_answer"} == UNSCOPED_TOOLS
    for tool in UNSCOPED_TOOLS:
        assert binding.check(tool, {"patient_id": "zzz"}) is None
    assert binding.bound is None
    for args in ({}, {"patient_id": 5}, {"patient_id": "bad id!"}):
        assert binding.check("get_medications", args) is None
    assert binding.bound is None


def test_unknown_tool_is_scoped_by_default() -> None:
    binding = PatientBinding()
    binding.check("future_tool", {"patient_id": "a"})
    assert binding.check("future_tool", {"patient_id": "b"}) is not None
