"""FHIR client with a host allowlist (SRS-003).

Every request, including absolute URLs, is checked against the allowlist before it is
sent; redirects are not followed. Only synthetic data on a local server is ever intended.
Design: docs/regulatory/architecture.md section 4.1.3.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Final, Protocol

import httpx

from fhir_agent.fhir.errors import (
    FhirHttpError,
    FhirResponseError,
    FhirTimeoutError,
    FhirUnavailableError,
    HostNotAllowedError,
    SearchLimitError,
)

JsonObject = dict[str, Any]

DEFAULT_BASE_URL: Final = "http://localhost:8080/fhir"
# "hapi" is the docker compose service name. Not configurable from the environment:
# adding a host is a reviewed code change (SRS-003, fail closed).
DEFAULT_ALLOWED_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "hapi"})
_FHIR_JSON: Final = "application/fhir+json"
_TYPE_RE: Final = re.compile(r"^[A-Z][A-Za-z]+$")
_DETAIL_MAX: Final = 500
SEARCH_PAGE_SIZE: Final = 200  # _count sent on the first page (SRS-005)
SEARCH_MAX_MATCHES: Final = 5000  # ceiling per search (SRS-010)


@dataclass(frozen=True)
class SearchResult:
    """Result of a complete search: every page followed (SRS-005, SRS-010)."""

    resource_type: str
    matches: tuple[JsonObject, ...]
    included: tuple[JsonObject, ...]
    pages: int


class FhirReader(Protocol):
    """Read-only FHIR access: the only thing the tools layer can reach (SRS-005)."""

    def search(self, resource_type: str, params: Sequence[tuple[str, str]]) -> SearchResult: ...


@dataclass(frozen=True)
class FhirSettings:
    """Client settings (SRS-003)."""

    base_url: str = DEFAULT_BASE_URL
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS
    timeout_s: float = 120.0

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> FhirSettings:
        """Read ``FHIR_BASE_URL`` only; the allowlist is never read from the environment."""
        if environ is None:
            import os

            environ = os.environ
        return cls(base_url=environ.get("FHIR_BASE_URL", DEFAULT_BASE_URL))


def _check_host(url: httpx.URL, allowed: frozenset[str]) -> None:
    host = url.host.lower()
    if host not in {h.lower() for h in allowed}:
        raise HostNotAllowedError(host, allowed)


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
        issues = body.get("issue", []) if isinstance(body, dict) else []
        texts = [
            str(i.get("diagnostics") or i.get("details", {}).get("text") or "")
            for i in issues
            if isinstance(i, dict)
        ]
        text = "; ".join(t for t in texts if t)
    except (ValueError, AttributeError):
        text = ""
    return (text or response.reason_phrase or "")[:_DETAIL_MAX]


class FhirClient:
    """Synchronous FHIR R4 client restricted to allowlisted hosts (SRS-003)."""

    def __init__(
        self,
        settings: FhirSettings | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings or FhirSettings()
        base = httpx.URL(self._settings.base_url)
        if base.scheme not in ("http", "https") or not base.host:
            raise ValueError(f"invalid FHIR base URL: {self._settings.base_url!r}")
        _check_host(base, self._settings.allowed_hosts)
        self._base = self._settings.base_url.rstrip("/")
        self._http = httpx.Client(
            timeout=self._settings.timeout_s,
            follow_redirects=False,
            transport=transport,
            headers={"Accept": _FHIR_JSON},
        )

    def __enter__(self) -> FhirClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _send(self, request: httpx.Request) -> JsonObject:
        # Single choke point: re-check the host of the final absolute URL (SRS-003).
        _check_host(request.url, self._settings.allowed_hosts)
        url = str(request.url)
        try:
            response = self._http.send(request)
        except httpx.TimeoutException as exc:
            raise FhirTimeoutError(url, exc) from exc
        except httpx.TransportError as exc:
            raise FhirUnavailableError(url, exc) from exc
        if response.status_code >= 400:
            raise FhirHttpError(response.status_code, url, _detail(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise FhirHttpError(response.status_code, url, "response is not JSON") from exc
        if not isinstance(body, dict):
            raise FhirHttpError(response.status_code, url, "response is not a JSON object")
        return body

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        no_cache: bool = False,
    ) -> JsonObject:
        headers = {"Accept": _FHIR_JSON}
        if json_body is not None:
            headers["Content-Type"] = _FHIR_JSON
        if no_cache:
            headers["Cache-Control"] = "no-cache"
        request = self._http.build_request(
            method, url, headers=headers, json=dict(json_body) if json_body is not None else None
        )
        if json_body is not None:
            request.headers["Content-Type"] = _FHIR_JSON
        return self._send(request)

    def capabilities(self) -> JsonObject:
        """GET [base]/metadata."""
        return self._request("GET", f"{self._base}/metadata")

    def transaction(self, bundle: Mapping[str, Any]) -> JsonObject:
        """POST [base] with a transaction Bundle."""
        return self._request("POST", self._base, json_body=bundle)

    def count(self, resource_type: str) -> int:
        """GET [base]/<Type>?_summary=count and return ``Bundle.total``."""
        if not _TYPE_RE.fullmatch(resource_type):
            raise ValueError(f"invalid resource type: {resource_type!r}")
        body = self._request("GET", f"{self._base}/{resource_type}?_summary=count", no_cache=True)
        total = body.get("total")
        if not isinstance(total, int):
            raise FhirHttpError(200, f"{self._base}/{resource_type}", "Bundle.total missing")
        return total

    def search(
        self,
        resource_type: str,
        params: Sequence[tuple[str, str]],
        *,
        max_matches: int = SEARCH_MAX_MATCHES,
    ) -> SearchResult:
        """GET [base]/<Type>?<params>&_count=200 and follow ``next`` links (SRS-005).

        The method is always GET and the path is always the resource type, so no
        write or operation can be reached through this method.
        """
        if not _TYPE_RE.fullmatch(resource_type):
            raise ValueError(f"invalid resource type: {resource_type!r}")
        query: list[tuple[str, str | int | float | bool | None]] = [
            *params,
            ("_count", str(SEARCH_PAGE_SIZE)),
        ]
        request = self._http.build_request(
            "GET",
            f"{self._base}/{resource_type}",
            params=query,
            headers={"Accept": _FHIR_JSON, "Cache-Control": "no-cache"},
        )
        max_pages = max_matches // SEARCH_PAGE_SIZE + 2
        matches: list[JsonObject] = []
        included: list[JsonObject] = []
        visited: set[str] = set()
        pages = 0
        while True:
            url = str(request.url)
            if url in visited or pages >= max_pages:
                raise FhirResponseError(url, "paging loop or too many pages")
            visited.add(url)
            body = self._send(request)
            pages += 1
            _collect_page(body, url, matches, included)
            if len(matches) > max_matches:
                raise SearchLimitError(resource_type, max_matches)
            next_url = _next_link(body, url, self._base)
            if next_url is None:
                break
            request = self._http.build_request(
                "GET",
                next_url,
                headers={"Accept": _FHIR_JSON, "Cache-Control": "no-cache"},
            )
        return SearchResult(resource_type, tuple(matches), tuple(included), pages)


def _collect_page(
    body: JsonObject, url: str, matches: list[JsonObject], included: list[JsonObject]
) -> None:
    if body.get("resourceType") != "Bundle" or body.get("type") != "searchset":
        raise FhirResponseError(url, "response is not a searchset Bundle")
    entries = body.get("entry", [])
    if not isinstance(entries, list):
        raise FhirResponseError(url, "Bundle.entry is not a list")
    for entry in entries:
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if (
            not isinstance(resource, dict)
            or not isinstance(resource.get("resourceType"), str)
            or not isinstance(resource.get("id"), str)
        ):
            raise FhirResponseError(url, "entry without a resource with resourceType and id")
        search = entry.get("search")
        mode = search.get("mode") if isinstance(search, dict) else None
        if mode is None or mode == "match":
            matches.append(resource)
        elif mode == "include":
            included.append(resource)
        elif mode != "outcome":
            raise FhirResponseError(url, f"unexpected search mode {mode!r}")


def _next_link(body: JsonObject, url: str, base: str) -> str | None:
    links = body.get("link", [])
    if not isinstance(links, list):
        raise FhirResponseError(url, "Bundle.link is not a list")
    for link in links:
        if isinstance(link, dict) and link.get("relation") == "next":
            target = link.get("url")
            if not isinstance(target, str) or not (
                target.startswith(base + "?") or target.startswith(base + "/")
            ):
                raise FhirResponseError(url, f"next link outside the FHIR base: {target!r}")
            return target
    return None
