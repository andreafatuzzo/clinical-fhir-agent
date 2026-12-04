"""Unit tests: reference date in the system prompt, record version 2 (SRS-023)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import anyio
import pytest

from fhir_agent.agent.loop import Agent
from fhir_agent.agent.prompts import (
    REFERENCE_DATE_PLACEHOLDER,
    load_system_prompt,
    reference_date_from_manifest,
    render_system_prompt,
)
from fhir_agent.fhir.errors import ManifestError
from fhir_agent.llm.fake import ScriptedProvider
from tests.unit.test_agent_loop import (  # type: ignore[import-not-found]
    REF,
    SETTINGS,
    StubSession,
    envelope,
    run,
    submit,
    tool_turn,
)

REPO = Path(__file__).resolve().parents[2]


def test_render_replaces_the_single_placeholder() -> None:
    out = render_system_prompt(f"today {REFERENCE_DATE_PLACEHOLDER}.", date(2026, 3, 9))
    assert out == "today 2026-03-09."


@pytest.mark.parametrize("template", ["no placeholder", "{{today}} and {{today}}"])
def test_render_rejects_wrong_placeholder_count(template: str) -> None:
    with pytest.raises(ValueError):
        render_system_prompt(template, REF)


def test_committed_template_has_one_placeholder_and_renders() -> None:
    template = (REPO / "src/fhir_agent/agent/system_prompt.md").read_text(encoding="utf-8")
    assert template.count(REFERENCE_DATE_PLACEHOLDER) == 1
    prompt = load_system_prompt(date(2025, 12, 31))
    assert "2025-12-31" in prompt and "{{" not in prompt
    assert "as their recorded display" in prompt


def test_reference_date_from_committed_manifest() -> None:
    manifest = REPO / "data/bundles/manifest.json"
    expected = date.fromisoformat(json.loads(manifest.read_text("utf-8"))["reference_date"])
    assert reference_date_from_manifest(manifest) == expected


def test_reference_date_from_bad_manifest_raises(tmp_path: Path) -> None:
    bad = tmp_path / "m.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(ManifestError):
        reference_date_from_manifest(bad)


def test_agent_needs_exactly_one_of_date_and_prompt() -> None:
    provider = ScriptedProvider(SETTINGS, [])
    with pytest.raises(ValueError):
        Agent(provider, StubSession())
    with pytest.raises(ValueError):
        Agent(provider, StubSession(), reference_date=REF, system_prompt="P")


def test_verbatim_prompt_records_no_reference_date() -> None:
    provider = ScriptedProvider(SETTINGS, [[submit("x")]])

    async def go() -> object:
        return await Agent(provider, StubSession(), system_prompt="P").run("q")

    result = anyio.run(go)
    assert result.record.to_json()["reference_date"] is None  # type: ignore[attr-defined]
    assert provider.systems == ["P"]


def test_prompt_digest_follows_the_reference_date() -> None:
    first, _, _ = run([submit("x")])
    provider = ScriptedProvider(SETTINGS, [[submit("x")]])

    async def go() -> object:
        return await Agent(provider, StubSession(), reference_date=date(2020, 1, 2)).run("q")

    other = anyio.run(go)
    a = first.record.to_json()
    b = other.record.to_json()  # type: ignore[attr-defined]
    assert a["reference_date"] == REF.isoformat() and b["reference_date"] == "2020-01-02"
    assert a["digests"]["system_prompt_sha256"] != b["digests"]["system_prompt_sha256"]
    assert "2020-01-02" in provider.systems[0]


def test_record_v2_total_and_complete_per_call() -> None:
    body = json.loads(envelope("MedicationRequest/m1")) | {"total": 120, "complete": False}
    session = StubSession({"get_medications": json.dumps(body)})
    result, _, _ = run(
        [
            tool_turn(("get_medications", {"patient_id": "p1"}), ("nope", {})),
            submit("x", []),
        ],
        session,
    )
    rec = result.record.to_json()
    assert rec["record_version"] == 2
    ok_call, blocked_call = rec["tool_calls"][:2]
    keys = list(ok_call)
    assert keys.index("total") == keys.index("status") + 1
    assert keys[keys.index("status") + 2] == "complete"
    assert ok_call["total"] == 120 and ok_call["complete"] is False
    assert blocked_call["total"] is None and blocked_call["complete"] is None
