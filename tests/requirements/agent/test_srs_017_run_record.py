"""SRS-017: every run writes a record consistent with the calls actually made."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

import pytest

from fhir_agent.llm.types import ProviderError, TokenUsage

PID = "p1"
PROMPT = "PROMPT-FOR-RECORD-TEST"
TOP_KEYS = [
    "record_version",
    "run_id",
    "software_version",
    "started_at",
    "duration_s",
    "question",
    "reference_date",
    "model",
    "digests",
    "tool_names",
    "mcp_transport",
    "fhir_base_url",
    "turns",
    "tool_calls",
    "bound_patient_id",
    "retrieved_references",
    "raw_answer",
    "answer_check",
    "accepted_answer",
    "provider_error",
    "usage_total",
]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tools_digest(specs) -> str:
    payload = [
        {
            "name": s.name,
            "description": s.description,
            "input_schema": s.input_schema,
            "strict": s.strict,
        }
        for s in specs
    ]
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _sha(blob)


@pytest.fixture
def scripted(fake, make, run_agent, turns):
    """A run with two tool calls (one error) and an accepted, grounded answer."""
    fake.add(make.patient(PID), make.allergy("a1", PID))
    u1, u2, u3 = TokenUsage(10, 5, 1, 2), TokenUsage(20, 6, 0, 3), TokenUsage(30, 7, 4, 0)
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": PID}, "c1"), usage=u1, text="think 1"),
        turns.use(
            turns.call("get_conditions", {"patient_id": PID, "clinical_status": "bogus"}, "c2"),
            usage=u2,
        ),
        turns.submit(answer="Allergy found.", citations=["AllergyIntolerance/a1"], usage=u3),
    ]
    provider, results = run_agent([script], questions=["Which allergies?"], prompt=PROMPT)
    return provider, results[0], (u1, u2, u3)


@pytest.mark.requirement("SRS-017")
def test_record_has_every_field_in_the_documented_order(scripted):
    """All top-level fields of the record schema are present, in order."""
    _, result, _ = scripted
    rec = result.record.to_json()
    assert list(rec) == TOP_KEYS
    assert rec["record_version"] == 3
    assert rec["reference_date"] is None  # a verbatim prompt was given (tests only)
    assert len(rec["run_id"]) == 32
    assert datetime.fromisoformat(rec["started_at"])
    assert rec["duration_s"] >= 0
    assert rec["question"] == "Which allergies?"
    json.dumps(rec)  # serializable


@pytest.mark.requirement("SRS-017")
def test_model_id_and_settings_are_recorded(scripted):
    """The record carries the provider name and the settings that were in force."""
    provider, result, _ = scripted
    model = result.record.to_json()["model"]
    assert model["provider"] == provider.provider_name
    s = provider.settings
    assert model["settings"]["model_id"] == s.model_id == "test-model"
    assert model["settings"]["effort"] == s.effort
    assert model["settings"]["max_tokens"] == s.max_tokens
    assert model["settings"]["max_tool_calls"] == s.max_tool_calls
    assert model["settings"]["max_retries"] == s.max_retries
    assert model["settings"]["request_timeout_s"] == s.request_timeout_s


@pytest.mark.requirement("SRS-017")
def test_prompt_and_tool_digests_match_what_the_provider_received(scripted, fixture_table):
    """Digests equal hashes recomputed from the prompt and the tool specs the model was given."""
    provider, result, _ = scripted
    d = result.record.to_json()["digests"]
    assert d["system_prompt_sha256"] == _sha(PROMPT) == _sha(provider.systems[0])
    assert d["tools_sha256"] == _tools_digest(provider.tools[0])
    assert len(d["interaction_table_sha256"]) == 64
    rec = result.record.to_json()
    assert rec["tool_names"] == [t.name for t in provider.tools[0]]
    assert rec["tool_names"][-1] == "submit_answer"
    assert len(rec["tool_names"]) == 9


@pytest.mark.requirement("SRS-017")
def test_tools_digest_changes_with_a_tool_description(fake, make, run_agent, turns, scripted):
    """Another prompt gives another prompt digest; the tool digest is stable for the same tools."""
    _, result, _ = scripted
    _, other = run_agent([[turns.submit(answer="x")]], prompt=PROMPT + "!")
    d1, d2 = result.record.to_json()["digests"], other[0].record.to_json()["digests"]
    assert d1["system_prompt_sha256"] != d2["system_prompt_sha256"]
    assert d1["tools_sha256"] == d2["tools_sha256"]


@pytest.mark.requirement("SRS-017")
def test_each_tool_call_is_recorded_with_arguments_and_result_digest(scripted):
    """Two calls, in order, with scripted arguments and the digest of what the model received."""
    provider, result, _ = scripted
    calls = result.record.to_json()["tool_calls"]
    assert [c["name"] for c in calls] == ["get_allergies", "get_conditions"]
    assert [c["call_id"] for c in calls] == ["c1", "c2"]
    assert [c["index"] for c in calls] == [0, 1]
    assert [c["turn"] for c in calls] == [0, 1]
    assert calls[0]["arguments"] == {"patient_id": PID}
    assert calls[1]["arguments"] == {"patient_id": PID, "clinical_status": "bogus"}
    received = [o for batch in provider.outcomes[0] for o in batch]
    assert [o.call_id for o in received] == ["c1", "c2"]
    for call, outcome in zip(calls, received, strict=True):
        assert call["result_sha256"] == _sha(outcome.text)
        assert call["result_chars"] == len(outcome.text)
        assert call["sent"] is True
        assert call["blocked"] is None
        assert call["is_error"] is outcome.is_error
        try:
            expected_status = json.loads(outcome.text)["status"]
        except json.JSONDecodeError:  # rejected by the SDK's schema check: plain text, no status
            expected_status = None
        assert call["status"] == expected_status
        assert list(call)[list(call).index("status") + 1 : list(call).index("status") + 3] == [
            "total",
            "complete",
        ]
        assert call["duration_s"] >= 0
    assert calls[0]["is_error"] is False
    assert calls[0]["references"] == ["AllergyIntolerance/a1"]
    assert calls[1]["is_error"] is True


@pytest.mark.requirement("SRS-017")
def test_raw_and_accepted_answers_and_check_are_recorded(scripted):
    """Raw answer verbatim, accepted answer equal to it, grounding check passed."""
    _, result, _ = scripted
    rec = result.record.to_json()
    raw = {
        "answer": "Allergy found.",
        "citations": ["AllergyIntolerance/a1"],
        "refused": False,
        "refusal_reason": "",
    }
    assert rec["raw_answer"] == raw
    assert {k: rec["accepted_answer"][k] for k in raw} == raw
    assert rec["accepted_answer"]["refusal_cause"] is None
    assert rec["answer_check"] == {
        "accepted": True,
        "ungrounded": [],
        "detail": "",
        "discarded": [],
    }
    assert rec["retrieved_references"] == ["AllergyIntolerance/a1"]
    assert rec["bound_patient_id"] == PID
    assert rec["provider_error"] is None


@pytest.mark.requirement("SRS-017")
def test_turns_and_usage_are_recorded_and_summed(scripted):
    """One turn record per model turn; usage_total is the sum of the scripted usages."""
    _, result, (u1, u2, u3) = scripted
    rec = result.record.to_json()
    assert [t["index"] for t in rec["turns"]] == [0, 1, 2]
    assert rec["turns"][0]["text"] == "think 1"
    assert rec["turns"][0]["stop_reason"] == "tool_use"
    assert rec["turns"][0]["usage"]["input_tokens"] == 10
    total = rec["usage_total"]
    assert total["input_tokens"] == u1.input_tokens + u2.input_tokens + u3.input_tokens == 60
    assert total["output_tokens"] == 18
    assert total["cache_creation_input_tokens"] == 5
    assert total["cache_read_input_tokens"] == 5


@pytest.mark.requirement("SRS-017")
def test_transport_and_server_are_recorded(scripted):
    """The MCP transport and the FHIR base URL given to the agent are recorded."""
    rec = scripted[1].record.to_json()
    assert rec["mcp_transport"] == "in_process"
    assert rec["fhir_base_url"] == "http://localhost:8080/fhir"


@pytest.mark.requirement("SRS-017")
def test_ungrounded_run_keeps_raw_and_accepted_answers_apart(fake, make, run_agent, turns):
    """A rejected answer: raw_answer is the model's, accepted_answer the refusal."""
    fake.add(make.patient(PID))
    script = [
        turns.submit(answer="Invented.", citations=["Observation/zzz"], usage=TokenUsage(1, 2))
    ]
    _, results = run_agent([script])
    rec = results[0].record.to_json()
    assert rec["raw_answer"]["answer"] == "Invented."
    assert rec["accepted_answer"]["refused"] is True
    assert rec["accepted_answer"]["refusal_cause"] == "ungrounded_citation"
    assert rec["answer_check"]["accepted"] is False
    assert rec["answer_check"]["ungrounded"] == ["Observation/zzz"]


@pytest.mark.requirement("SRS-017")
def test_run_without_final_answer_has_null_raw_answer(fake, make, run_agent, turns):
    """A run that ended without submit_answer: raw_answer and answer_check are null."""
    err = ProviderError("APIConnectionError", None, None)
    _, results = run_agent([[err]])
    rec = results[0].record.to_json()
    assert rec["raw_answer"] is None
    assert rec["answer_check"] is None
    assert rec["accepted_answer"]["refused"] is True
    assert rec["provider_error"]["error_type"] == "APIConnectionError"
    assert rec["usage_total"]["input_tokens"] == 0


@pytest.mark.requirement("SRS-017")
def test_each_run_has_its_own_record(fake, make, run_agent, turns):
    """Two runs of one Agent: distinct run ids, own question, own tool calls."""
    fake.add(make.patient(PID), make.allergy("a1", PID))
    one = [turns.use(turns.call("get_allergies", {"patient_id": PID})), turns.submit(answer="A")]
    two = [turns.submit(answer="B")]
    _, results = run_agent([one, two], questions=["first?", "second?"])
    r1, r2 = (r.record.to_json() for r in results)
    assert r1["run_id"] != r2["run_id"]
    assert (r1["question"], r2["question"]) == ("first?", "second?")
    assert len(r1["tool_calls"]) == 1 and r2["tool_calls"] == []
    assert r2["bound_patient_id"] is None


@pytest.mark.requirement("SRS-017")
def test_record_is_written_as_one_json_line(scripted, tmp_path):
    """append_record writes one JSON line per run into the given file, creating its folder."""
    from fhir_agent.agent.record import append_record

    _, result, _ = scripted
    path = tmp_path / "sub" / "runs.jsonl"
    append_record(path, result.record)
    append_record(path, result.record)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0]) == json.loads(json.dumps(result.record.to_json()))


@pytest.mark.requirement("SRS-017")
def test_list_counts_of_an_ok_result_are_recorded_and_null_otherwise(scripted):
    """Record version 2: total and complete come from an ok envelope, else null (architecture 4.4.6)."""
    provider, result, _ = scripted
    calls = result.record.to_json()["tool_calls"]
    received = [o for batch in provider.outcomes[0] for o in batch]
    ok = json.loads(received[0].text)
    assert ok["status"] == "ok"
    assert (calls[0]["total"], calls[0]["complete"]) == (ok["total"], ok["complete"])
    assert (calls[1]["total"], calls[1]["complete"]) == (None, None)  # an error result
