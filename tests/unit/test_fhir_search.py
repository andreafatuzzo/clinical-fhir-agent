"""Unit tests of FhirClient.search (paging, next-link checks, page checks, timeouts)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import (
    FhirHttpError,
    FhirResponseError,
    FhirTimeoutError,
    FhirUnavailableError,
    SearchLimitError,
)

BASE = "http://localhost:8080/fhir"


def _bundle(ids: list[str], next_url: str | None = None, mode: str | None = None) -> dict[str, Any]:
    entries = []
    for i in ids:
        entry: dict[str, Any] = {"resource": {"resourceType": "Observation", "id": i}}
        if mode:
            entry["search"] = {"mode": mode}
        entries.append(entry)
    body: dict[str, Any] = {"resourceType": "Bundle", "type": "searchset", "entry": entries}
    if next_url:
        body["link"] = [{"relation": "next", "url": next_url}]
    return body


def _client(handler: Any) -> FhirClient:
    return FhirClient(FhirSettings(), transport=httpx.MockTransport(handler))


def _json(body: Any) -> httpx.Response:
    return httpx.Response(
        200, content=json.dumps(body), headers={"content-type": "application/json"}
    )


def test_single_page_get_only() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json(_bundle(["a", "b"]))

    result = _client(handler).search("Observation", [("patient", "Patient/p1"), ("code", "x|y")])
    assert [m["id"] for m in result.matches] == ["a", "b"]
    assert result.pages == 1
    (req,) = seen
    assert req.method == "GET"
    assert req.url.path == "/fhir/Observation"
    assert req.url.params["_count"] == "200"
    assert req.url.params["code"] == "x|y"
    assert req.headers["cache-control"] == "no-cache"


def test_follows_next_links_and_splits_includes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "page" not in request.url.params:
            return _json(_bundle(["a"], f"{BASE}?_getpages=1&page=2"))
        body = _bundle(["b"])
        body["entry"].append(
            {
                "resource": {"resourceType": "Medication", "id": "m"},
                "search": {"mode": "include"},
            }
        )
        body["entry"].append(
            {
                "resource": {"resourceType": "OperationOutcome", "id": "o"},
                "search": {"mode": "outcome"},
            }
        )
        return _json(body)

    result = _client(handler).search("Observation", [])
    assert [m["id"] for m in result.matches] == ["a", "b"]
    assert [m["id"] for m in result.included] == ["m"]
    assert result.pages == 2


@pytest.mark.parametrize("target", ["http://evil.example/fhir?x=1", f"{BASE}evil?x=1", None])
def test_next_link_outside_base_rejected(target: str | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = _bundle(["a"])
        body["link"] = [{"relation": "next", "url": target}]
        return _json(body)

    with pytest.raises(FhirResponseError):
        _client(handler).search("Observation", [])


def test_next_link_loop_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json(_bundle(["a"], str(request.url)))

    with pytest.raises(FhirResponseError):
        _client(handler).search("Observation", [])


def test_match_ceiling() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json(_bundle(["a", "b", "c"]))

    with pytest.raises(SearchLimitError) as exc:
        _client(handler).search("Observation", [], max_matches=2)
    assert exc.value.max_matches == 2


@pytest.mark.parametrize(
    "body",
    [
        {"resourceType": "Patient", "id": "x"},
        {"resourceType": "Bundle", "type": "collection"},
        {"resourceType": "Bundle", "type": "searchset", "entry": [{"foo": 1}]},
        {
            "resourceType": "Bundle",
            "type": "searchset",
            "entry": [{"resource": {"resourceType": "Observation"}}],
        },
        _bundle(["a"], mode="weird"),
    ],
)
def test_invalid_pages(body: dict[str, Any]) -> None:
    with pytest.raises(FhirResponseError):
        _client(lambda r: _json(body)).search("Observation", [])


def test_error_mapping() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    with pytest.raises(FhirTimeoutError):
        _client(timeout).search("Observation", [])
    with pytest.raises(FhirUnavailableError) as exc:
        _client(refused).search("Observation", [])
    assert not isinstance(exc.value, FhirTimeoutError)
    with pytest.raises(FhirHttpError) as http:
        _client(lambda r: httpx.Response(500)).search("Observation", [])
    assert http.value.status_code == 500


def test_bad_resource_type() -> None:
    with pytest.raises(ValueError):
        _client(lambda r: _json(_bundle([]))).search("Observation/../x", [])
