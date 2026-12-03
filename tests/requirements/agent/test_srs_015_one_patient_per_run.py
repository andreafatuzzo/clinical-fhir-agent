"""SRS-015: once bound to a patient, calls for another patient are refused before the MCP server."""

from __future__ import annotations

import json

import pytest

A, B = "pat-a", "pat-b"

SCOPED = [
    "get_patient_overview",
    "get_medications",
    "get_observations",
    "get_conditions",
    "get_allergies",
    "get_encounters",
]


def _seed(fake, make):
    fake.add(
        make.patient(A, family="Alpha"),
        make.patient(B, family="Beta"),
        make.allergy("al-a", A),
        make.allergy("al-b", B),
    )


def _requests_for(fake, pid):
    return [u for _, u in fake.requests if pid in u]


def _final(turns):
    return turns.submit(answer="Done.", citations=[])


def _envelope(provider, run=0):
    """The envelopes the model received, flattened in order."""
    return [
        (o.call_id, o.is_error, json.loads(o.text))
        for batch in provider.outcomes[run]
        for o in batch
    ]


@pytest.mark.requirement("SRS-015")
@pytest.mark.parametrize("tool", SCOPED)
def test_second_patient_never_reaches_the_fhir_server(fake, make, run_agent, turns, tool):
    """Bind to A, then ask each scoped tool for B: no request mentions B; the model gets patient_mismatch."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": A}, "first")),
        turns.use(turns.call(tool, {"patient_id": B}, "second")),
        _final(turns),
    ]
    provider, results = run_agent([script])
    assert _requests_for(fake, B) == []
    assert _requests_for(fake, A) != []
    first, second = _envelope(provider)
    assert first[1] is False
    assert second[0] == "second"
    assert second[1] is True
    assert second[2]["status"] == "error"
    assert second[2]["error"]["cause"] == "patient_mismatch"
    assert second[2]["patient_id"] == B
    assert A in second[2]["error"]["detail"]
    rec = results[0].record.to_json()
    assert rec["bound_patient_id"] == A
    blocked = [c for c in rec["tool_calls"] if c["blocked"]]
    assert [c["blocked"] for c in blocked] == ["patient_mismatch"]
    assert blocked[0]["sent"] is False and blocked[0]["is_error"] is True


@pytest.mark.requirement("SRS-015")
def test_blocked_data_of_second_patient_cannot_be_cited(fake, make, run_agent, turns):
    """B's allergy is never retrieved, so citing it is refused as ungrounded."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": A}, "1")),
        turns.use(turns.call("get_allergies", {"patient_id": B}, "2")),
        turns.submit(answer="B's allergy.", citations=["AllergyIntolerance/al-b"]),
    ]
    _, results = run_agent([script])
    assert results[0].answer.refused is True
    assert results[0].answer.refusal_reason == "ungrounded citation"


@pytest.mark.requirement("SRS-015")
@pytest.mark.parametrize("spelling", ["Patient/pat-a", "pat-a"])
def test_prefixed_and_bare_id_are_the_same_patient(fake, make, run_agent, turns, spelling):
    """'Patient/pat-a' and 'pat-a' denote one patient: neither is blocked after the other."""
    _seed(fake, make)
    other = "pat-a" if spelling.startswith("Patient/") else "Patient/pat-a"
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": spelling}, "1")),
        turns.use(turns.call("get_conditions", {"patient_id": other}, "2")),
        _final(turns),
    ]
    provider, results = run_agent([script])
    envs = _envelope(provider)
    assert [e[1] for e in envs] == [False, False]
    assert all(c["blocked"] is None for c in results[0].record.to_json()["tool_calls"])


@pytest.mark.requirement("SRS-015")
def test_search_patients_is_never_blocked(fake, make, run_agent, turns):
    """After binding to A, search_patients (which may list B) is sent."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": A}, "1")),
        turns.use(turns.call("search_patients", {"name": "Beta"}, "2")),
        _final(turns),
    ]
    provider, results = run_agent([script])
    search = _envelope(provider)[1]
    assert search[1] is False
    assert search[2]["status"] == "ok"
    calls = results[0].record.to_json()["tool_calls"]
    assert calls[1]["sent"] is True and calls[1]["blocked"] is None
    assert results[0].record.to_json()["bound_patient_id"] == A


@pytest.mark.requirement("SRS-015")
def test_check_interaction_is_never_blocked(fake, make, run_agent, turns):
    """check_interaction carries no patient and is sent after binding."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": A}, "1")),
        turns.use(
            turns.call("check_interaction", {"drug_a": "warfarin", "drug_b": "aspirin"}, "2")
        ),
        _final(turns),
    ]
    provider, results = run_agent([script])
    inter = _envelope(provider)[1]
    assert inter[1] is False and inter[2]["status"] == "ok"
    assert results[0].record.to_json()["tool_calls"][1]["blocked"] is None


@pytest.mark.requirement("SRS-015")
def test_search_patients_does_not_bind(fake, make, run_agent, turns):
    """Searching first leaves the run unbound: the first scoped call decides the patient."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("search_patients", {"name": "Alpha"}, "1")),
        turns.use(turns.call("get_allergies", {"patient_id": B}, "2")),
        _final(turns),
    ]
    _, results = run_agent([script])
    rec = results[0].record.to_json()
    assert rec["bound_patient_id"] == B
    assert rec["tool_calls"][1]["blocked"] is None


@pytest.mark.requirement("SRS-015")
def test_binding_is_per_run(fake, make, run_agent, turns):
    """A new run of the same Agent starts unbound: patient B is allowed in run 2."""
    _seed(fake, make)
    run1 = [turns.use(turns.call("get_allergies", {"patient_id": A}, "1")), _final(turns)]
    run2 = [turns.use(turns.call("get_allergies", {"patient_id": B}, "1")), _final(turns)]
    _, results = run_agent([run1, run2])
    assert results[0].record.to_json()["bound_patient_id"] == A
    assert results[1].record.to_json()["bound_patient_id"] == B
    assert all(c["blocked"] is None for c in results[1].record.to_json()["tool_calls"])


@pytest.mark.requirement("SRS-015")
def test_blocked_calls_count_toward_the_cap(fake, make, run_agent, turns):
    """A model that keeps asking for another patient stops at the tool call limit."""
    _seed(fake, make)
    script = [turns.use(turns.call("get_allergies", {"patient_id": A}, "0"))]
    script += [
        turns.use(turns.call("get_allergies", {"patient_id": B}, str(i))) for i in range(1, 6)
    ]
    script.append(_final(turns))
    _, results = run_agent([script], max_tool_calls=3)
    assert results[0].answer.refusal_cause == "tool_call_limit"
    assert len(results[0].record.to_json()["tool_calls"]) == 3
    assert _requests_for(fake, B) == []


@pytest.mark.requirement("SRS-015")
def test_first_call_with_unknown_patient_still_binds(fake, make, run_agent, turns):
    """The first scoped call binds even if the patient does not exist; switching afterwards is blocked."""
    _seed(fake, make)
    script = [
        turns.use(turns.call("get_allergies", {"patient_id": "ghost"}, "1")),
        turns.use(turns.call("get_allergies", {"patient_id": A}, "2")),
        _final(turns),
    ]
    provider, results = run_agent([script])
    _, second = _envelope(provider)
    assert second[2]["error"]["cause"] == "patient_mismatch"
    assert results[0].record.to_json()["bound_patient_id"] == "ghost"
    assert _requests_for(fake, A) == []
