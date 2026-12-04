"""Unit tests: CLI arguments, exit codes and output (no network, no key)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fhir_agent import __main__ as cli
from fhir_agent.agent.answer import FinalAnswer, RefusalCause
from fhir_agent.agent.loop import RunResult
from fhir_agent.agent.session import ToolTransportError
from fhir_agent.llm.types import ConfigurationError


def test_usage_errors_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2
    assert cli.main(["ask"]) == 2
    assert cli.main(["ask", "--model", "gpt-x", "q"]) == 2
    assert cli.main(["ask", "   "]) == 2
    assert cli.main(["ask", "x" * 4001]) == 2


def test_missing_key_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert cli.main(["ask", "question"]) == 3
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_host_not_allowed_exits_3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("FHIR_BASE_URL", "https://hapi.fhir.org/baseR4")
    assert cli.main(["ask", "question"]) == 3


def _stub(monkeypatch: pytest.MonkeyPatch, outcome: object) -> None:
    async def fake_run(model: str, question: str, manifest: Path) -> RunResult:
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, RunResult)
        return outcome

    monkeypatch.setattr(cli, "_run", fake_run)


def test_exit_codes_for_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for error, code in (
        (ConfigurationError("x"), 3),
        (ToolTransportError("x"), 5),
        (RuntimeError("secret sdk text"), 1),
    ):
        _stub(monkeypatch, error)
        assert cli.main(["ask", "question"]) == code
    assert "secret sdk text" not in capsys.readouterr().err


def test_refusal_is_exit_0_and_record_appended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fhir_agent.llm.types import StopKind
    from tests.unit.test_agent_loop import run, stop_turn  # type: ignore[import-not-found]

    result, _, _ = run([stop_turn(StopKind.MAX_TOKENS)])
    assert result.answer.refusal_cause is RefusalCause.MAX_TOKENS
    _stub(monkeypatch, result)
    record = tmp_path / "r" / "runs.jsonl"
    assert cli.main(["ask", "--record", str(record), "question"]) == 0
    captured = capsys.readouterr()
    printed = json.loads(captured.out)
    assert isinstance(result.answer, FinalAnswer) and printed == result.answer.to_json()
    assert "refused" in captured.err and "max_tokens" in captured.err
    assert len(record.read_text(encoding="utf-8").splitlines()) == 1


def test_manifest_option_is_passed_and_bad_manifest_exits_3(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fhir_agent.fhir.errors import ManifestError

    seen: list[Path] = []

    async def fake_run(model: str, question: str, manifest: Path) -> RunResult:
        seen.append(manifest)
        raise ManifestError("bad manifest")

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.main(["ask", "--manifest", str(tmp_path / "m.json"), "question"]) == 3
    assert cli.main(["ask", "question"]) == 3
    assert seen == [tmp_path / "m.json", Path("data/bundles/manifest.json")]
