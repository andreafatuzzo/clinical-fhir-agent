"""Unit tests of the FHIR client (httpx.MockTransport, no network)."""

from __future__ import annotations

import httpx
import pytest

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import FhirHttpError, FhirUnavailableError, HostNotAllowedError


def _client(handler: httpx.MockTransport, base: str = "http://localhost:8080/fhir") -> FhirClient:
    return FhirClient(FhirSettings(base_url=base), transport=handler)


def test_from_env_reads_only_base_url() -> None:
    s = FhirSettings.from_env({"FHIR_BASE_URL": "http://hapi:8080/fhir", "FHIR_ALLOWED_HOSTS": "x"})
    assert s.base_url == "http://hapi:8080/fhir"
    assert "x" not in s.allowed_hosts
    assert FhirSettings.from_env({}).base_url == "http://localhost:8080/fhir"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "hapi", "LOCALHOST"])
def test_allowed_hosts(host: str) -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"resourceType": "CapabilityStatement"})

    with _client(httpx.MockTransport(handler), f"http://{host}:8080/fhir") as c:
        assert c.capabilities()["resourceType"] == "CapabilityStatement"
    assert str(seen[0].url).endswith("/fhir/metadata")


@pytest.mark.parametrize(
    "host", ["hapi.fhir.org", "evil.localhost", "localhost.evil.com", "10.0.0.1"]
)
def test_blocked_hosts_send_nothing(host: str) -> None:
    seen: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json={}))
    with pytest.raises(HostNotAllowedError) as info:
        _client(transport, f"https://{host}/fhir")
    assert info.value.host == host
    assert host in str(info.value)
    assert seen == []


def test_bad_scheme_or_empty_host() -> None:
    t = httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ValueError):
        _client(t, "ftp://localhost/fhir")
    with pytest.raises(ValueError):
        _client(t, "http:///fhir")


def test_request_to_other_host_is_refused() -> None:
    seen: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json={}))
    with _client(transport) as c, pytest.raises(HostNotAllowedError):
        c._send(httpx.Request("GET", "http://example.org/fhir?page=2"))
    assert seen == []


def test_redirect_not_followed() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://example.org/"})

    with _client(httpx.MockTransport(handler)) as c, pytest.raises(FhirHttpError) as info:
        c.capabilities()
    assert info.value.status_code == 302


def test_count_headers_and_total() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"resourceType": "Bundle", "total": 7})

    with _client(httpx.MockTransport(handler)) as c:
        assert c.count("Patient") == 7
        with pytest.raises(ValueError):
            c.count("Patient/../x")
    req = seen[0]
    assert req.url.query == b"_summary=count"
    assert req.headers["cache-control"] == "no-cache"
    assert req.headers["accept"] == "application/fhir+json"


def test_transaction_posts_fhir_json() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response"})

    with _client(httpx.MockTransport(handler)) as c:
        c.transaction({"resourceType": "Bundle", "type": "transaction"})
    assert seen[0].method == "POST"
    assert seen[0].headers["content-type"] == "application/fhir+json"
    assert str(seen[0].url) == "http://localhost:8080/fhir"


def test_error_mapping() -> None:
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with _client(httpx.MockTransport(down)) as c, pytest.raises(FhirUnavailableError) as info:
        c.capabilities()
    assert "localhost" in str(info.value)

    outcome = {"resourceType": "OperationOutcome", "issue": [{"diagnostics": "x" * 900}]}
    transport = httpx.MockTransport(lambda r: httpx.Response(409, json=outcome))
    with _client(transport) as c, pytest.raises(FhirHttpError) as http_info:
        c.transaction({})
    assert http_info.value.status_code == 409
    assert len(http_info.value.detail) == 500
