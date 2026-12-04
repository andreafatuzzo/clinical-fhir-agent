"""Unit tests: the agent loop with ScriptedProvider and a stub ToolSession; run record."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import anyio
import pytest

from fhir_agent.agent.answer import SUBMIT_ANSWER, RefusalCause
from fhir_agent.agent.loop import Agent, RunResult
from fhir_agent.agent.prompts import load_system_prompt
from fhir_agent.agent.record import append_record, sha256_text, tools_digest
from fhir_agent.agent.session import ToolTransportError
from fhir_agent.llm.fake import ScriptedProvider, ScriptStep
from fhir_agent.llm.settings import MODELS, ModelSettings
from fhir_agent.llm.types import (
    LLMTurn,
    ProviderError,
    StopKind,
    TokenUsage,
    ToolCall,
    ToolOutcome,
    ToolSpec,
)

SETTINGS = MODELS["claude-haiku-5-5"]
REF = date(2026, 6, 1)
SPECS = tuple(
    ToolSpec(n, f"{n} description", {"type": "object"})
    for n in ("search_patients", "get_medications", "get_allergies", "check_interaction")
)


def envelope(*refs: str, status: str = "ok") -> str:
    return json.dumps({"status": status, "items": [{"reference": r} for r in refs]})


class StubSession:
    transport = "stub"

    def __init__(self, results: dict[str, str] | None = None, fail: bool = False) -> None:
        self.results = results or {}
        self.fail = fail
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.list_calls = 0

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        self.list_calls += 1
        return SPECS

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        if self.fail:
            raise ToolTransportError("boom")
        self.sent.append((name, arguments))
        return self.results.get(name, envelope()), False


def tool_turn(*calls: tuple[str, dict[str, Any]], usage: TokenUsage | None = None) -> LLMTurn:
    tcs = tuple(ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(calls))
    return LLMTurn(
        StopKind.TOOL_USE, "tool_use", "thinking aloud", tcs, usage or TokenUsage(1, 2, 3, 4),
        "model-x", "req_1",
    )  # fmt: skip


def submit(answer: str = "ok", citations: list[str] | None = None, **extra: Any) -> LLMTurn:
    args = {
        "answer": answer,
        "citations": citations or [],
        "refused": False,
        "refusal_reason": "",
    } | extra
    return tool_turn(("submit_answer", args), usage=TokenUsage(10, 20))


def stop_turn(kind: StopKind, text: str = "") -> LLMTurn:
    return LLMTurn(kind, kind.value, text, (), TokenUsage())


def run(
    script: list[ScriptStep],
    session: StubSession | None = None,
    settings: ModelSettings = SETTINGS,
    question: str = "What?",
) -> tuple[RunResult, ScriptedProvider, StubSession]:
    provider = ScriptedProvider(settings, [script])
    stub = session or StubSession()

    async def go() -> RunResult:
        return await Agent(provider, stub, reference_date=REF, fhir_base_url="http://x/fhir").run(
            question
        )

    return anyio.run(go), provider, stub


def test_answer_accepted_with_grounded_citation() -> None:
    session = StubSession({"get_medications": envelope("MedicationRequest/m1")})
    result, provider, _ = run(
        [
            tool_turn(("get_medications", {"patient_id": "p1"})),
            submit("Drug X", ["MedicationRequest/m1"]),
        ],
        session,
    )
    assert not result.answer.refused and result.answer.citations == ("MedicationRequest/m1",)
    assert provider.questions == ["What?"]
    assert provider.tools[0][-1] == SUBMIT_ANSWER and len(provider.tools[0]) == 5
    assert provider.systems == [load_system_prompt(REF)]


def test_ungrounded_citation_refuses_and_keeps_raw_answer() -> None:
    result, _, _ = run([submit("x", ["Condition/c1"])])
    assert result.answer.refusal_cause is RefusalCause.UNGROUNDED_CITATION
    assert result.answer.refusal_reason == "ungrounded citation"
    rec = result.record.to_json()
    assert rec["raw_answer"]["citations"] == ["Condition/c1"]
    assert rec["answer_check"] == {
        "accepted": False,
        "ungrounded": ["Condition/c1"],
        "detail": "ungrounded citation",
        "discarded": [],
    }


def test_refusal_with_extra_content_is_a_model_refusal_srs_028() -> None:
    """SRS-028: discarded content stays in raw_answer and is listed in answer_check."""
    result, _, _ = run(
        [submit("text", ["Condition/c1"], refused=True, refusal_reason="no tool returns it")]
    )
    assert result.answer.refusal_cause is RefusalCause.MODEL
    assert result.answer.refusal_reason == "no tool returns it"
    assert result.answer.answer == "" and result.answer.citations == ()
    rec = result.record.to_json()
    assert rec["raw_answer"]["answer"] == "text"
    assert rec["raw_answer"]["citations"] == ["Condition/c1"]
    assert rec["answer_check"]["accepted"] is True
    assert rec["answer_check"]["discarded"] == ["answer", "citations"]


def test_reference_from_previous_run_does_not_ground() -> None:
    session = StubSession({"get_medications": envelope("MedicationRequest/m1")})
    provider = ScriptedProvider(
        SETTINGS,
        [
            [
                tool_turn(("get_medications", {"patient_id": "p1"})),
                submit("a", ["MedicationRequest/m1"]),
            ],
            [submit("a", ["MedicationRequest/m1"])],
        ],
    )

    async def go() -> tuple[RunResult, RunResult]:
        agent = Agent(provider, session, reference_date=REF)
        return await agent.run("one"), await agent.run("two")

    first, second = anyio.run(go)
    assert not first.answer.refused
    assert second.answer.refusal_cause is RefusalCause.UNGROUNDED_CITATION
    assert session.list_calls == 1


@pytest.mark.parametrize(
    ("turn", "cause"),
    [
        (stop_turn(StopKind.REFUSAL), RefusalCause.SAFETY_REFUSAL),
        (stop_turn(StopKind.MAX_TOKENS), RefusalCause.MAX_TOKENS),
        (stop_turn(StopKind.CONTEXT_WINDOW), RefusalCause.CONTEXT_WINDOW),
        (stop_turn(StopKind.OTHER), RefusalCause.UNEXPECTED_STOP),
        (stop_turn(StopKind.END_TURN, "just text"), RefusalCause.NO_FINAL_ANSWER),
        (submit(refused=True), RefusalCause.MALFORMED_ANSWER),
    ],
)
def test_single_turn_refusal_causes(turn: LLMTurn, cause: RefusalCause) -> None:
    result, _, _ = run([turn])
    assert result.answer.refused and result.answer.refusal_cause is cause
    assert result.answer.answer == "" and result.answer.citations == ()


def test_truncated_stop_wins_over_tool_calls() -> None:
    truncated = LLMTurn(
        StopKind.MAX_TOKENS, "max_tokens", "", (ToolCall("c", "get_allergies", {}),), TokenUsage()
    )
    result, _, session = run([truncated])
    assert result.answer.refusal_cause is RefusalCause.MAX_TOKENS and session.sent == []


def test_provider_error_recorded_without_text() -> None:
    result, _, _ = run([ProviderError("APIStatusError", 401, "req_9")])
    assert result.answer.refusal_cause is RefusalCause.PROVIDER_ERROR
    assert result.record.to_json()["provider_error"] == {
        "error_type": "APIStatusError",
        "status_code": 401,
        "request_id": "req_9",
    }
    assert result.record.raw_answer is None and result.record.answer_check is None


def test_submit_with_other_call_or_twice_is_malformed() -> None:
    args = {"answer": "a", "citations": [], "refused": False, "refusal_reason": ""}
    mixed = tool_turn(("get_allergies", {"patient_id": "p"}), ("submit_answer", args))
    twice = tool_turn(("submit_answer", args), ("submit_answer", args))
    for turn in (mixed, twice):
        result, _, session = run([turn])
        assert result.answer.refusal_cause is RefusalCause.MALFORMED_ANSWER
        assert session.sent == []


def test_tool_call_cap_executes_exactly_max_calls() -> None:
    settings = ModelSettings("claude-haiku-5-5", "medium", 16000, 3, 300.0, 2)
    script: list[ScriptStep] = [tool_turn(("get_allergies", {"patient_id": "p"}))] * 5
    result, _provider, session = run(script, settings=settings)
    assert result.answer.refusal_cause is RefusalCause.TOOL_CALL_LIMIT
    assert len(session.sent) == 3 and len(result.record.tool_calls) == 3
    assert len(result.record.turns) == 4


def test_cap_inside_one_response() -> None:
    settings = ModelSettings("claude-haiku-5-5", "medium", 16000, 2, 300.0, 2)
    call = ("get_allergies", {"patient_id": "p"})
    result, _, session = run([tool_turn(call, call, call)], settings=settings)
    assert result.answer.refusal_cause is RefusalCause.TOOL_CALL_LIMIT
    assert len(session.sent) == 2


def test_transport_error_ends_run() -> None:
    result, _, _ = run([tool_turn(("get_allergies", {"patient_id": "p"}))], StubSession(fail=True))
    assert result.answer.refusal_cause is RefusalCause.TOOL_TRANSPORT
    assert result.answer.refusal_reason == "tool server failure"


def test_unknown_tool_gets_error_envelope_and_is_not_sent() -> None:
    seen: list[ToolOutcome] = []

    def after(outcomes: Any) -> LLMTurn:
        seen.extend(outcomes)
        return submit("done")

    result, _, session = run([tool_turn(("delete_everything", {})), after])
    assert session.sent == [] and not result.answer.refused
    body = json.loads(seen[0].text)
    assert seen[0].is_error and body["error"]["cause"] == "invalid_argument"
    assert result.record.tool_calls[0].blocked == "unknown_tool"
    assert result.record.tool_calls[0].sent is False


def test_patient_guard_blocks_second_patient_and_counts_toward_cap() -> None:
    seen: list[ToolOutcome] = []

    def after(outcomes: Any) -> LLMTurn:
        seen.extend(outcomes)
        return submit("done")

    result, _, session = run(
        [
            tool_turn(("get_allergies", {"patient_id": "Patient/A"})),
            tool_turn(("get_allergies", {"patient_id": "B"}), ("check_interaction", {"drug_a": "a", "drug_b": "b"})),
            after,
        ]
    )  # fmt: skip
    assert [c[1].get("patient_id") for c in session.sent] == ["Patient/A", None]
    blocked = json.loads(seen[0].text)
    assert seen[0].is_error and blocked["error"]["cause"] == "patient_mismatch"
    assert blocked["patient_id"] == "B" and blocked["limit"] == 0
    assert "bound to patient A" in blocked["error"]["detail"]
    assert not seen[1].is_error
    calls = result.record.tool_calls
    assert [c.blocked for c in calls] == [None, "patient_mismatch", None]
    assert result.record.bound_patient_id == "A" and len(calls) == 3


def test_binding_on_first_call_even_if_patient_not_found() -> None:
    session = StubSession({"get_allergies": envelope(status="error")})
    result, _, s = run(
        [
            tool_turn(("get_allergies", {"patient_id": "wrong"})),
            tool_turn(("get_allergies", {"patient_id": "right"})),
            submit("x"),
        ],
        session,
    )
    assert result.record.bound_patient_id == "wrong" and len(s.sent) == 1


def test_question_validation() -> None:
    for bad in ("", "   ", "x" * 4001):
        with pytest.raises(ValueError):
            run([submit()], question=bad)
    run([submit()], question="x" * 4000)


def test_run_record_fields_and_digests() -> None:
    session = StubSession(
        {
            "get_medications": json.dumps(
                {
                    "status": "ok",
                    "items": [
                        {
                            "reference": "MedicationRequest/m1",
                            "resolvedMedication": {"reference": "Medication/a"},
                        }
                    ],
                }
            ),
            "get_allergies": envelope("AllergyIntolerance/a1"),
        }
    )
    result, provider, _ = run(
        [
            tool_turn(("get_medications", {"patient_id": "p1"}), ("get_allergies", {"patient_id": "p1"})),
            submit("ok", ["Medication/a"]),
        ],
        session,
    )  # fmt: skip
    rec = result.record.to_json()
    assert list(rec) == [
        "record_version", "run_id", "software_version", "started_at", "duration_s", "question",
        "reference_date", "model", "digests", "tool_names", "mcp_transport", "fhir_base_url", "turns", "tool_calls",
        "bound_patient_id", "retrieved_references", "raw_answer", "answer_check",
        "accepted_answer", "provider_error", "usage_total",
    ]  # fmt: skip
    assert rec["model"] == {"provider": "scripted", "settings": SETTINGS.to_json()}
    assert rec["tool_names"][-1] == "submit_answer" and rec["mcp_transport"] == "stub"
    assert rec["fhir_base_url"] == "http://x/fhir" and rec["bound_patient_id"] == "p1"
    assert rec["retrieved_references"] == sorted(
        ["MedicationRequest/m1", "Medication/a", "AllergyIntolerance/a1"]
    )
    digests = rec["digests"]
    assert (
        digests["system_prompt_sha256"] == hashlib.sha256(provider.systems[0].encode()).hexdigest()
    )
    assert digests["tools_sha256"] == tools_digest(provider.tools[0])
    assert len(digests["interaction_table_sha256"]) == 64
    for call, received in zip(rec["tool_calls"], provider.outcomes[0][0], strict=True):
        assert call["result_sha256"] == sha256_text(received.text)
        assert call["result_chars"] == len(received.text) and call["sent"] is True
        assert call["status"] == "ok" and call["blocked"] is None
    assert rec["tool_calls"][0]["references"] == ["Medication/a", "MedicationRequest/m1"]
    assert rec["usage_total"] == {
        "input_tokens": 11, "output_tokens": 22, "cache_creation_input_tokens": 3,
        "cache_read_input_tokens": 4,
    }  # fmt: skip
    assert rec["turns"][0]["served_model"] == "model-x" and rec["turns"][0]["index"] == 0
    assert rec["raw_answer"]["answer"] == "ok" and rec["answer_check"]["accepted"] is True
    assert rec["accepted_answer"]["refusal_cause"] is None


def test_tools_digest_changes_with_description() -> None:
    changed = (ToolSpec("search_patients", "other", {"type": "object"}), *SPECS[1:])
    assert tools_digest(SPECS) != tools_digest(changed)
    assert tools_digest(SPECS) == tools_digest(SPECS)


def test_append_record_writes_json_lines(tmp_path: Path) -> None:
    result, _, _ = run([submit("naïve")])
    path = tmp_path / "nested" / "runs.jsonl"
    append_record(path, result.record)
    append_record(path, result.record)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[0]) == result.record.to_json()
    assert "naïve" in lines[0] and "na" + chr(92) + "u00" not in lines[0]  # ensure_ascii=False
    assert ", " not in lines[0] and '": ' not in lines[0]  # compact separators


def test_system_prompt_is_committed_text() -> None:
    prompt = load_system_prompt(REF)
    assert "submit_answer" in prompt and "check_interaction" in prompt and "\r" not in prompt
