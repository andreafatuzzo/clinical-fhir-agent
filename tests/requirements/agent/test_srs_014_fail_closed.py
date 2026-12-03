"""SRS-014: every failure path ends in a refusal naming the cause, never a partial answer."""

from __future__ import annotations

import pytest

from fhir_agent.agent.session import ToolTransportError
from fhir_agent.llm.types import ProviderError

PID = "p1"

REASONS = {
    "tool_call_limit": "tool call limit reached",
    "provider_error": "LLM provider error after retries",
    "no_final_answer": "no final answer: the model ended without submitting one",
    "malformed_answer": "malformed final answer",
    "max_tokens": "response exceeded the output token limit",
    "safety_refusal": "the model provider stopped the response (refusal)",
    "context_window": "conversation exceeded the model's context window",
    "unexpected_stop": "unexpected stop of the model response",
    "tool_transport_error": "tool server failure",
}


def _seed(fake, make):
    fake.add(make.patient(PID), make.allergy("a1", PID))


def _allergies(turns, cid="c"):
    return turns.call("get_allergies", {"patient_id": PID}, cid)


def _assert_refused(result, cause):
    ans = result.answer
    assert ans.refused is True
    assert ans.answer == ""
    assert list(ans.citations) == []
    assert ans.refusal_cause == cause
    assert ans.refusal_reason == REASONS[cause]
    rec = result.record.to_json()
    assert rec["accepted_answer"]["refusal_cause"] == cause
    assert rec["accepted_answer"]["answer"] == ""
    assert rec["accepted_answer"]["citations"] == []


@pytest.mark.requirement("SRS-014")
def test_tool_call_limit_records_exactly_the_cap_and_sends_no_more(fake, make, run_agent, turns):
    """Cap 3: the 4th call (second of its turn) is not executed; later steps are never played."""
    _seed(fake, make)
    script = [
        turns.use(_allergies(turns, "1"), _allergies(turns, "2")),
        turns.use(_allergies(turns, "3"), _allergies(turns, "4")),
        turns.use(_allergies(turns, "5")),
        turns.submit(answer="Partial guess.", citations=["AllergyIntolerance/a1"]),
    ]
    provider, results = run_agent([script], max_tool_calls=3)
    _assert_refused(results[0], "tool_call_limit")
    calls = results[0].record.to_json()["tool_calls"]
    assert len(calls) == 3
    assert all(c["sent"] for c in calls)
    # Requests made by the 3 calls equal those of a reference run with 3 calls and a submit.
    n_limit = len(fake.requests)
    fake.requests.clear()
    ref = [
        turns.use(_allergies(turns, "1"), _allergies(turns, "2")),
        turns.use(_allergies(turns, "3")),
        turns.submit(answer="ok", citations=[]),
    ]
    run_agent([ref], max_tool_calls=3)
    assert n_limit == len(fake.requests)
    # The model never received a result for the 4th call.
    received = [o.call_id for batch in provider.outcomes[0] for o in batch]
    assert received == ["1", "2"]


@pytest.mark.requirement("SRS-014")
def test_cap_one_with_a_model_that_keeps_calling_tools(fake, make, run_agent, turns):
    """With cap 1 and a model that keeps calling tools, the run still ends in one refusal."""
    _seed(fake, make)
    script = [turns.use(_allergies(turns, "1")), turns.use(_allergies(turns, "2"))]
    _, results = run_agent([script], max_tool_calls=1)
    _assert_refused(results[0], "tool_call_limit")
    assert len(results[0].record.to_json()["tool_calls"]) == 1


@pytest.mark.requirement("SRS-014")
def test_provider_error_after_retries(fake, make, run_agent, turns):
    """A ProviderError (retries exhausted) ends in a refusal; the record keeps the error fields only."""
    _seed(fake, make)
    err = ProviderError("APIStatusError", 529, "req_9")
    _, results = run_agent([[turns.use(_allergies(turns)), err]])
    _assert_refused(results[0], "provider_error")
    rec = results[0].record.to_json()
    assert rec["provider_error"] == {
        "error_type": "APIStatusError",
        "status_code": 529,
        "request_id": "req_9",
    }


@pytest.mark.requirement("SRS-014")
def test_provider_error_on_first_turn(fake, make, run_agent, turns):
    """A failure before any tool call is also a refusal."""
    _, results = run_agent([[ProviderError("ConnectError", None, None)]])
    _assert_refused(results[0], "provider_error")
    assert results[0].record.to_json()["tool_calls"] == []


@pytest.mark.requirement("SRS-014")
def test_text_only_end_is_no_final_answer(fake, make, run_agent, turns):
    """A turn that ends with prose and no submit_answer is not an answer; the prose is not returned."""
    _seed(fake, make)
    text = turns.stop(turns.StopKind.END_TURN, "end_turn", text="The patient has a peanut allergy.")
    _, results = run_agent([[turns.use(_allergies(turns)), text]])
    _assert_refused(results[0], "no_final_answer")
    assert "peanut" not in results[0].answer.refusal_reason


@pytest.mark.requirement("SRS-014")
def test_malformed_submit(fake, make, run_agent, turns):
    """A submit_answer with the wrong shape is refused as malformed."""
    bad = turns.use(turns.call("submit_answer", {"answer": "x"}, "s"))
    _, results = run_agent([[bad]])
    _assert_refused(results[0], "malformed_answer")


@pytest.mark.requirement("SRS-014")
def test_submit_together_with_another_call_is_malformed(fake, make, run_agent, turns):
    """submit_answer in the same response as another call cannot have seen that call's result."""
    _seed(fake, make)
    good = {"answer": "A", "citations": [], "refused": False, "refusal_reason": ""}
    both = turns.use(_allergies(turns), turns.call("submit_answer", good, "s"))
    _, results = run_agent([[both]])
    _assert_refused(results[0], "malformed_answer")


@pytest.mark.requirement("SRS-014")
def test_two_submits_in_one_response_are_malformed(fake, make, run_agent, turns):
    """Two submit_answer calls in one response are refused."""
    good = {"answer": "A", "citations": [], "refused": False, "refusal_reason": ""}
    two = turns.use(
        turns.call("submit_answer", good, "s1"), turns.call("submit_answer", good, "s2")
    )
    _, results = run_agent([[two]])
    _assert_refused(results[0], "malformed_answer")


@pytest.mark.requirement("SRS-014")
@pytest.mark.parametrize(
    ("kind", "raw", "cause"),
    [
        ("MAX_TOKENS", "max_tokens", "max_tokens"),
        ("REFUSAL", "refusal", "safety_refusal"),
        ("CONTEXT_WINDOW", "model_context_window_exceeded", "context_window"),
        ("OTHER", "pause_turn", "unexpected_stop"),
    ],
)
def test_abnormal_stop_reasons(fake, make, run_agent, turns, kind, raw, cause):
    """Truncated, provider-refused, context-overflow and unknown stops each end in their own refusal."""
    _seed(fake, make)
    stop = turns.stop(getattr(turns.StopKind, kind), raw, text="partial text")
    _, results = run_agent([[turns.use(_allergies(turns)), stop]])
    _assert_refused(results[0], cause)


@pytest.mark.requirement("SRS-014")
def test_truncated_submit_is_not_accepted(fake, make, run_agent, turns):
    """A max_tokens stop that carries a (possibly cut) submit_answer is not accepted as an answer."""
    good = {"answer": "Cut off", "citations": [], "refused": False, "refusal_reason": ""}
    stop = turns.stop(
        turns.StopKind.MAX_TOKENS, "max_tokens", calls=(turns.call("submit_answer", good, "s"),)
    )
    _, results = run_agent([[stop]])
    _assert_refused(results[0], "max_tokens")


class _FailingSession:
    """Delegates listing; every tool call fails at the transport level."""

    def __init__(self, inner):
        self._inner = inner
        self.transport = inner.transport

    async def list_tools(self):
        return await self._inner.list_tools()

    async def call_tool(self, name, arguments):
        raise ToolTransportError("BrokenPipeError")


@pytest.mark.requirement("SRS-014")
def test_tool_transport_error(fake, make, run_agent, turns):
    """A tool-server failure (not a tool error) ends the run in a refusal, no guess."""
    _seed(fake, make)
    script = [
        turns.use(_allergies(turns)),
        turns.submit(answer="Guess.", citations=["AllergyIntolerance/a1"]),
    ]
    _, results = run_agent([script], wrap=_FailingSession)
    _assert_refused(results[0], "tool_transport_error")
    assert "BrokenPipe" not in results[0].answer.refusal_reason


@pytest.mark.requirement("SRS-014")
def test_every_failure_leaves_a_complete_record(fake, make, run_agent, turns):
    """A failed run still has a record: question, settings, and the refusal as accepted answer."""
    _, results = run_agent([[ProviderError("X", 500, None)]], questions=["What is X?"])
    rec = results[0].record.to_json()
    assert rec["question"] == "What is X?"
    assert rec["raw_answer"] is None
    assert rec["answer_check"] is None
    assert rec["model"]["settings"]["model_id"] == "test-model"
