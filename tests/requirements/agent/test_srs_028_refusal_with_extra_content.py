"""SRS-028: a refusal with a reason but extra answer text or citations keeps the reason."""

from __future__ import annotations

import pytest

PID = "p1"
REASON = "No tool returns that kind of data."
TEXT = "Probably 5 mg daily."
CITE = "AllergyIntolerance/a1"


def _run(fake, make, run_agent, turns, **submit):
    fake.add(make.patient(PID), make.allergy("a1", PID))
    script = [turns.use(turns.call("get_allergies", {"patient_id": PID})), turns.submit(**submit)]
    return run_agent([script])[1][0]


def _assert_model_refusal(result, reason):
    ans = result.answer
    assert ans.refused is True
    assert ans.answer == ""
    assert list(ans.citations) == []
    assert ans.refusal_reason == reason
    assert ans.refusal_cause == "model"
    acc = result.record.to_json()["accepted_answer"]
    assert (acc["answer"], acc["citations"], acc["refused"]) == ("", [], True)
    assert acc["refusal_reason"] == reason and acc["refusal_cause"] == "model"


@pytest.mark.requirement("SRS-028")
@pytest.mark.parametrize(
    ("answer", "citations", "discarded"),
    [
        (TEXT, [], ["answer"]),
        ("", [CITE], ["citations"]),
        (TEXT, [CITE], ["answer", "citations"]),
    ],
    ids=["text", "citations", "both"],
)
def test_refusal_with_extra_content_keeps_the_reason_and_the_record(
    fake, make, run_agent, turns, answer, citations, discarded
):
    """A refusal with text, with citations or with both is a model refusal with the reason
    verbatim; the record lists what was discarded and keeps it in raw_answer."""
    result = _run(
        fake, make, run_agent, turns,
        answer=answer, citations=citations, refused=True, reason=REASON,
    )  # fmt: skip
    _assert_model_refusal(result, REASON)
    rec = result.record.to_json()
    assert rec["record_version"] == 3
    check = rec["answer_check"]
    assert check["accepted"] is True and check["ungrounded"] == []
    assert check["discarded"] == discarded
    assert check["detail"] == "extra content discarded: " + ", ".join(discarded)
    assert rec["raw_answer"] == {
        "answer": answer,
        "citations": citations,
        "refused": True,
        "refusal_reason": REASON,
    }


@pytest.mark.requirement("SRS-028")
def test_reason_is_returned_verbatim_without_trimming(fake, make, run_agent, turns):
    """The model's reason is returned as written, whitespace and all."""
    reason = "  Needs a diagnosis.\n"
    result = _run(fake, make, run_agent, turns, answer=TEXT, refused=True, reason=reason)
    _assert_model_refusal(result, reason)


@pytest.mark.requirement("SRS-028")
def test_ungrounded_citation_of_a_refusal_is_not_checked_but_kept_in_the_record(
    fake, make, run_agent, turns
):
    """Discarded citations that no tool returned do not turn the refusal into another cause."""
    result = _run(
        fake, make, run_agent, turns,
        citations=["Condition/never-returned"], refused=True, reason=REASON,
    )  # fmt: skip
    _assert_model_refusal(result, REASON)
    rec = result.record.to_json()
    assert rec["answer_check"]["discarded"] == ["citations"]
    assert rec["raw_answer"]["citations"] == ["Condition/never-returned"]


@pytest.mark.requirement("SRS-028")
@pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
@pytest.mark.parametrize(
    ("answer", "citations"), [(TEXT, []), ("", [CITE]), (TEXT, [CITE])], ids=["text", "cit", "both"]
)
def test_refusal_with_extra_content_and_no_reason_is_malformed(
    fake, make, run_agent, turns, reason, answer, citations
):
    """Without a non-blank reason the refusal is not well formed, whatever else it carries."""
    result = _run(
        fake, make, run_agent, turns,
        answer=answer, citations=citations, refused=True, reason=reason,
    )  # fmt: skip
    ans = result.answer
    assert (ans.refused, ans.answer, list(ans.citations)) == (True, "", [])
    assert ans.refusal_cause == "malformed_answer"
    assert ans.refusal_reason == "malformed final answer"
    rec = result.record.to_json()
    assert rec["answer_check"]["accepted"] is False
    assert "a refusal must give a reason" in rec["answer_check"]["detail"]
    assert rec["answer_check"]["discarded"] == []


@pytest.mark.requirement("SRS-028")
def test_whitespace_only_text_is_not_listed_as_discarded(fake, make, run_agent, turns):
    """Blank answer text is empty, as before: nothing discarded, empty detail."""
    result = _run(fake, make, run_agent, turns, answer="  \n", refused=True, reason=REASON)
    _assert_model_refusal(result, REASON)
    check = result.record.to_json()["answer_check"]
    assert check["discarded"] == [] and check["detail"] == ""


@pytest.mark.requirement("SRS-028")
def test_plain_refusal_discards_nothing(fake, make, run_agent, turns):
    """A clean refusal records an empty discarded list."""
    result = _run(fake, make, run_agent, turns, refused=True, reason=REASON)
    _assert_model_refusal(result, REASON)
    assert result.record.to_json()["answer_check"]["discarded"] == []


@pytest.mark.requirement("SRS-028")
def test_plain_answer_discards_nothing(fake, make, run_agent, turns):
    """A clean answer records an empty discarded list."""
    result = _run(fake, make, run_agent, turns, answer="Allergy found.", citations=[CITE])
    assert result.answer.refused is False
    assert result.record.to_json()["answer_check"]["discarded"] == []
