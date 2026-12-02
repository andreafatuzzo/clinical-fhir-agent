"""Requirement tests for SRS-003 (FHIR server address restriction).

No network and no server: the client runs on an ``httpx.MockTransport`` that records
calls. A refused host must leave the recorder empty (refused before any network call).
"""

from __future__ import annotations

import httpx
import pytest

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import HostNotAllowedError


class Recorder:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json={"resourceType": "Bundle", "total": 0})


def _client(base_url: str, rec: Recorder) -> FhirClient:
    return FhirClient(FhirSettings(base_url=base_url), transport=httpx.MockTransport(rec))


@pytest.mark.requirement("SRS-003")
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "hapi"])
def test_default_hosts_are_allowed(host: str) -> None:
    """Each default host: a request reaches the transport."""
    rec = Recorder()
    with _client(f"http://{host}:8080/fhir", rec) as client:
        assert client.count("Patient") == 0
    assert len(rec.requests) == 1
    assert rec.requests[0].url.host == host


@pytest.mark.requirement("SRS-003")
def test_default_allowlist_is_exactly_the_three_hosts() -> None:
    """Default settings: allowlist equals {localhost, 127.0.0.1, hapi}; default URL is local."""
    settings = FhirSettings()
    assert set(settings.allowed_hosts) == {"localhost", "127.0.0.1", "hapi"}
    assert httpx.URL(settings.base_url).host == "localhost"


@pytest.mark.requirement("SRS-003")
@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://hapi.fhir.org/baseR4", "hapi.fhir.org"),
        ("http://r4.smarthealthit.org", "r4.smarthealthit.org"),
        ("http://localhost.evil.com/fhir", "localhost.evil.com"),
        ("http://127.0.0.1.nip.io/fhir", "127.0.0.1.nip.io"),
        ("http://evil-localhost/fhir", "evil-localhost"),
        ("http://hapi.example.org/fhir", "hapi.example.org"),
        ("http://localhost@evil.com/fhir", "evil.com"),
        ("http://localhost:80@evil.com/fhir", "evil.com"),
        ("http://127.0.0.2:8080/fhir", "127.0.0.2"),
        ("http://[::1]:8080/fhir", "::1"),
        ("http://0.0.0.0:8080/fhir", "0.0.0.0"),
    ],
)
def test_other_hosts_are_refused_before_any_network_call(url: str, host: str) -> None:
    """Public sandbox, look-alikes, userinfo tricks and other loopback forms are refused.

    The transport is never invoked and the error names the (real) host.
    """
    rec = Recorder()
    with pytest.raises(HostNotAllowedError) as info, _client(url, rec) as client:
        client.count("Patient")
    assert rec.requests == []
    assert info.value.host == host
    assert host in str(info.value)


@pytest.mark.requirement("SRS-003")
def test_host_match_is_case_insensitive_but_exact() -> None:
    """LOCALHOST (same host) is allowed; a suffix of an allowed host is not."""
    rec = Recorder()
    with _client("http://LOCALHOST:8080/fhir", rec) as client:
        client.count("Patient")
    assert len(rec.requests) == 1
    with pytest.raises(HostNotAllowedError):
        _client("http://xlocalhost/fhir", rec)
    assert len(rec.requests) == 1


@pytest.mark.requirement("SRS-003")
def test_redirect_to_another_host_is_not_followed() -> None:
    """A local server answering 302 to a public host: the second host is never contacted."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://hapi.fhir.org/baseR4/Patient"})

    client = FhirClient(
        FhirSettings(base_url="http://localhost:8080/fhir"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(Exception):  # noqa: B017  # any error is fine; only the host list matters
        client.count("Patient")
    assert seen == ["localhost"]


@pytest.mark.requirement("SRS-003")
def test_allowlist_cannot_be_widened_from_the_environment() -> None:
    """from_env reads the base URL only: an env var naming extra hosts changes nothing."""
    env = {"FHIR_BASE_URL": "http://hapi.fhir.org/baseR4", "FHIR_ALLOWED_HOSTS": "hapi.fhir.org"}
    settings = FhirSettings.from_env(env)
    assert "hapi.fhir.org" not in settings.allowed_hosts
    rec = Recorder()
    with pytest.raises(HostNotAllowedError):
        _client(settings.base_url, rec)
    assert rec.requests == []
