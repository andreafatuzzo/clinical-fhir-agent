"""SRS-018: the API key comes only from ANTHROPIC_API_KEY and never reaches records, logs or errors."""

from __future__ import annotations

import json
import logging
import traceback

import anyio
import httpx2
import pytest

from fhir_agent.__main__ import main
from fhir_agent.agent.loop import Agent
from fhir_agent.agent.record import append_record
from fhir_agent.agent.session import in_process_tool_session
from fhir_agent.llm.anthropic_provider import AnthropicProvider, api_key_from_env
from fhir_agent.llm.settings import ModelSettings
from fhir_agent.llm.types import ConfigurationError
from fhir_agent.mcp_server.server import build_server

SENTINEL = "sk-ant-SENTINEL-7f3a9c1e-do-not-leak"
OTHER = "OTHER-CREDENTIAL-VALUE-55d1"
SETTINGS = ModelSettings("test-model", "medium", 1000, 4, 30.0, 0)


def _run_with_status(fake, monkeypatch, status, seen, body_extra=""):
    """Run the real AnthropicProvider on a MockTransport answering ``status``."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)
    key = api_key_from_env()

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(dict(request.headers))
        # The error body deliberately echoes the key, as a hostile or careless API might.
        msg = f"invalid x-api-key {SENTINEL} {body_extra}"
        return httpx2.Response(
            status,
            json={"type": "error", "error": {"type": "authentication_error", "message": msg}},
            headers={"request-id": "req_77"},
        )

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider(SETTINGS, api_key=key, http_client=client)

    async def go():
        server = build_server(fake.reader())
        async with in_process_tool_session(server) as session:
            return await Agent(provider, session, system_prompt="P").run("Which allergies?")

    return anyio.run(go)


@pytest.mark.requirement("SRS-018")
@pytest.mark.parametrize("status", [401, 403, 500])
def test_key_never_appears_after_an_api_failure(
    fake, monkeypatch, caplog, capsys, tmp_path, status
):
    """On 401/403/500 whose body echoes the key: not in the record, refusal, logs, stdout/stderr."""
    caplog.set_level(logging.DEBUG)
    logging.getLogger().setLevel(logging.DEBUG)
    seen: list[dict] = []
    result = _run_with_status(fake, monkeypatch, status, seen)

    assert seen, "the provider sent no request (test would be vacuous)"
    assert any(SENTINEL in v for v in seen[0].values()), "the key was not used for the request"

    assert result.answer.refused is True
    assert result.answer.refusal_cause == "provider_error"
    rec = result.record.to_json()
    assert rec["provider_error"]["status_code"] == status
    assert SENTINEL not in json.dumps(rec)
    assert SENTINEL not in json.dumps(result.answer.to_json())
    assert SENTINEL not in result.answer.refusal_reason

    path = tmp_path / "runs.jsonl"
    append_record(path, result.record)
    assert SENTINEL not in path.read_text(encoding="utf-8")

    assert SENTINEL not in caplog.text
    assert all(SENTINEL not in r.getMessage() for r in caplog.records)
    out = capsys.readouterr()
    assert SENTINEL not in out.out and SENTINEL not in out.err


@pytest.mark.requirement("SRS-018")
def test_key_never_appears_in_exception_text_of_the_provider(monkeypatch):
    """The ProviderError raised after a 401 carries no key and no API message text."""
    from fhir_agent.llm.types import ProviderError

    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            401, json={"type": "error", "error": {"type": "x", "message": f"bad {SENTINEL}"}}
        )

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider(SETTINGS, api_key=api_key_from_env(), http_client=client)
    conv = provider.start("S", [], "q")
    with pytest.raises(ProviderError) as info:
        anyio.run(conv.next_turn)
    err = info.value
    assert SENTINEL not in str(err) and SENTINEL not in repr(err)
    assert SENTINEL not in repr(err.__dict__)
    # What a printed traceback would show (suppressed context is not printed).
    assert SENTINEL not in "".join(traceback.format_exception(err))
    assert err.__cause__ is None


@pytest.mark.requirement("SRS-018")
def test_connection_failure_text_does_not_carry_the_key(fake, monkeypatch):
    """A transport exception that mentions the key does not reach the record."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(f"cannot connect with {SENTINEL}")

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider(SETTINGS, api_key=api_key_from_env(), http_client=client)

    async def go():
        async with in_process_tool_session(build_server(fake.reader())) as session:
            return await Agent(provider, session, system_prompt="P").run("q")

    result = anyio.run(go)
    assert result.answer.refusal_cause == "provider_error"
    assert SENTINEL not in json.dumps(result.record.to_json())


@pytest.mark.requirement("SRS-018")
def test_settings_in_the_record_hold_no_credential(monkeypatch):
    """Model settings, as written to every record, contain no key field or value."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)
    blob = json.dumps(SETTINGS.to_json())
    assert SENTINEL not in blob
    assert "key" not in blob.lower()


@pytest.mark.requirement("SRS-018")
def test_key_is_read_from_the_environment_variable(monkeypatch):
    """The value of ANTHROPIC_API_KEY is the key."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)
    assert api_key_from_env() == SENTINEL


@pytest.mark.requirement("SRS-018")
@pytest.mark.parametrize("blank", [None, "", "   "])
def test_unset_or_blank_key_is_a_configuration_error(monkeypatch, blank):
    """Unset, empty or blank variable: ConfigurationError, with no credential text."""
    if blank is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", blank)
    with pytest.raises(ConfigurationError):
        AnthropicProvider.from_env(SETTINGS)


OTHER_ENV = [
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_OAUTH_TOKEN",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_API_KEY_FILE",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "OPENAI_API_KEY",
    "CLAUDE_API_KEY",
]


@pytest.mark.requirement("SRS-018")
def test_other_credentials_and_sdk_profile_are_not_used(monkeypatch, tmp_path):
    """With the variable unset, other credential variables and an SDK profile directory are ignored."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    for name in OTHER_ENV:
        monkeypatch.setenv(name, OTHER)
    cfg = tmp_path / "anthropic-config"
    (cfg / "configs").mkdir(parents=True)
    (cfg / "credentials").mkdir()
    profile = {"authentication": {"type": "api_key", "api_key": OTHER}, "api_key": OTHER}
    (cfg / "configs" / "default.json").write_text(json.dumps(profile))
    (cfg / "credentials" / "default.json").write_text(
        json.dumps({"api_key": OTHER, "token": OTHER})
    )
    (cfg / "active_config").write_text("default")
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(cfg))

    with pytest.raises(ConfigurationError) as info:
        AnthropicProvider.from_env(SETTINGS)
    assert OTHER not in str(info.value)
    with pytest.raises(ConfigurationError):
        api_key_from_env()


@pytest.mark.requirement("SRS-018")
def test_cli_without_the_variable_exits_with_configuration_error(monkeypatch, tmp_path, capsys):
    """`ask` with ANTHROPIC_API_KEY unset exits 3 and prints no other credential value."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", OTHER)
    monkeypatch.chdir(tmp_path)
    code = main(["ask", "Which allergies does the patient have?"])
    out = capsys.readouterr()
    assert code == 3
    assert OTHER not in out.out and OTHER not in out.err
    assert not (tmp_path / "runs").exists()  # no run, no record


def _status_handler(status):
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status,
            json={"type": "error", "error": {"type": "x", "message": f"bad {SENTINEL}"}},
        )

    return handler


def _connect_handler(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError(f"cannot connect with {SENTINEL}")


@pytest.mark.requirement("SRS-018")
@pytest.mark.parametrize(
    "handler",
    [_status_handler(401), _status_handler(403), _status_handler(500), _connect_handler],
    ids=["401", "403", "500", "connection-error"],
)
def test_provider_error_reaches_no_sdk_exception_object(monkeypatch, handler):
    """The raised ProviderError has no __cause__ and no __context__: no SDK exception is reachable."""
    from fhir_agent.llm.types import ProviderError

    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    provider = AnthropicProvider(SETTINGS, api_key=api_key_from_env(), http_client=client)
    conv = provider.start("S", [], "q")
    with pytest.raises(ProviderError) as info:
        anyio.run(conv.next_turn)
    err = info.value
    assert err.__context__ is None
    assert err.__cause__ is None
    assert SENTINEL not in "".join(traceback.format_exception(err))
