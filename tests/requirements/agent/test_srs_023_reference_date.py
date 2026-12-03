"""SRS-023: the agent tells the model the cohort reference date, never the machine date."""

from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import pytest

from fhir_agent import __main__ as cli
from fhir_agent.agent.loop import Agent
from fhir_agent.agent.prompts import load_system_prompt, reference_date_from_manifest
from fhir_agent.agent.session import in_process_tool_session
from fhir_agent.fhir.errors import ManifestError
from fhir_agent.fhir.manifest import GeneratorInfo, build_manifest, manifest_to_bytes
from fhir_agent.llm.fake import ScriptedProvider
from fhir_agent.llm.settings import ModelSettings
from fhir_agent.mcp_server.server import build_server

REF_A = date(1999, 1, 2)
REF_B = date(1999, 1, 3)
MACHINE_DAY = date(2031, 5, 6)  # the clock is set to this day in the tests


def _manifest(path: Path, reference: date) -> Path:
    files = {"organizations.json": b'{"resourceType":"Bundle","entry":[]}'}
    manifest = build_manifest(
        files,
        generator=GeneratorInfo("Synthea", "0.0.0", "0" * 64),
        seed=1,
        clinician_seed=1,
        reference_date=reference,
        configuration={},
    )
    path.write_bytes(manifest_to_bytes(manifest))
    return path


@pytest.fixture
def clock_on_another_day(monkeypatch):
    """The machine clock reads MACHINE_DAY (time.time and time.localtime)."""
    epoch = time.mktime((MACHINE_DAY.year, MACHINE_DAY.month, MACHINE_DAY.day, 12, 0, 0, 0, 0, -1))
    monkeypatch.setattr(time, "time", lambda: epoch)
    real_localtime = time.localtime
    monkeypatch.setattr(time, "localtime", lambda secs=None: real_localtime(epoch))
    return MACHINE_DAY


@pytest.mark.requirement("SRS-023")
def test_system_prompt_received_by_the_provider_has_the_manifest_date(
    tmp_path, run_agent, turns, clock_on_another_day
):
    """The prompt sent to the provider contains the manifest date, not the machine date."""
    ref = reference_date_from_manifest(_manifest(tmp_path / "manifest.json", REF_A))
    assert ref == REF_A
    provider, results = run_agent([[turns.submit(answer="x")]], reference_date=ref)
    prompt = provider.systems[0]
    assert REF_A.isoformat() in prompt
    assert clock_on_another_day.isoformat() not in prompt
    assert date.today().isoformat() not in prompt
    assert results[0].record.to_json()["reference_date"] == REF_A.isoformat()


@pytest.mark.requirement("SRS-023")
def test_prompt_digest_changes_with_the_reference_date(run_agent, turns):
    """Two reference dates give two prompts and two digests; the same date gives the same."""
    _, a1 = run_agent([[turns.submit(answer="x")]], reference_date=REF_A)
    _, a2 = run_agent([[turns.submit(answer="x")]], reference_date=REF_A)
    _, b = run_agent([[turns.submit(answer="x")]], reference_date=REF_B)
    d = lambda r: r[0].record.to_json()["digests"]["system_prompt_sha256"]  # noqa: E731
    assert d(a1) == d(a2)
    assert d(a1) != d(b)


@pytest.mark.requirement("SRS-023")
def test_the_prompt_differs_only_in_the_date(run_agent, turns):
    """Everything but the date is identical between two reference dates."""
    pa, _ = run_agent([[turns.submit(answer="x")]], reference_date=REF_A)
    pb, _ = run_agent([[turns.submit(answer="x")]], reference_date=REF_B)
    assert pa.systems[0] != pb.systems[0]
    assert pa.systems[0].replace(REF_A.isoformat(), "D") == pb.systems[0].replace(
        REF_B.isoformat(), "D"
    )
    assert pa.systems[0] == load_system_prompt(REF_A)


@pytest.mark.requirement("SRS-023")
def test_the_committed_prompt_names_the_date_once_and_has_no_placeholder_left(run_agent, turns):
    """The rendered prompt contains the date once and no unreplaced placeholder."""
    provider, _ = run_agent([[turns.submit(answer="x")]], reference_date=REF_A)
    prompt = provider.systems[0]
    assert prompt.count(REF_A.isoformat()) == 1
    assert "{{" not in prompt


@pytest.mark.requirement("SRS-023")
def test_agent_needs_exactly_one_of_reference_date_and_system_prompt():
    """Neither or both raises ValueError, before any run."""
    provider = ScriptedProvider.__new__(ScriptedProvider)

    class Session:  # never used: the constructor refuses first
        pass

    with pytest.raises(ValueError):
        Agent(provider, Session())  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Agent(provider, Session(), reference_date=REF_A, system_prompt="p")  # type: ignore[arg-type]


@pytest.mark.requirement("SRS-023")
def test_manifest_problems_are_reported_not_replaced_by_the_clock(tmp_path):
    """A missing or invalid manifest raises ManifestError; no date is invented."""
    with pytest.raises(ManifestError):
        reference_date_from_manifest(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(ManifestError):
        reference_date_from_manifest(bad)


@pytest.mark.requirement("SRS-023")
def test_cli_ask_reads_the_manifest_date(
    monkeypatch, tmp_path, fake, fixture_table, turns, clock_on_another_day, capsys
):
    """`ask --manifest` sends the manifest date to the provider and records it."""
    manifest = _manifest(tmp_path / "manifest.json", REF_A)
    provider = ScriptedProvider(
        ModelSettings("test-model", "medium", 1000, 12, 30.0, 0),
        [[turns.submit(answer="x")]],
    )

    @asynccontextmanager
    async def session(_base_url):
        async with in_process_tool_session(
            build_server(fake.reader(), table=fixture_table.table)
        ) as s:
            yield s

    monkeypatch.setattr(cli, "AnthropicProvider", lambda *a, **k: provider)
    monkeypatch.setattr(cli, "api_key_from_env", lambda: "test-key")
    monkeypatch.setattr(cli, "stdio_tool_session", session)
    record = tmp_path / "runs.jsonl"
    code = cli.main(["ask", "--manifest", str(manifest), "--record", str(record), "Which?"])
    assert code == 0
    assert REF_A.isoformat() in provider.systems[0]
    assert MACHINE_DAY.isoformat() not in provider.systems[0]
    assert json.loads(record.read_text("utf-8"))["reference_date"] == REF_A.isoformat()


@pytest.mark.requirement("SRS-023")
def test_cli_ask_with_an_unreadable_manifest_exits_3(monkeypatch, tmp_path, capsys):
    """`ask` with a missing or invalid manifest exits 3 and starts no run."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert cli.main(["ask", "--manifest", str(tmp_path / "nope.json"), "Which?"]) == 3
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    assert cli.main(["ask", "--manifest", str(bad), "Which?"]) == 3
