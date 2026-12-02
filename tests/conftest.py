"""Shared test infrastructure (no requirement marker, never loads data).

Tests marked ``needs_fhir`` need the local HAPI server loaded with the committed cohort.
A probe of ``capabilities()`` runs once per session when such tests are collected:
unreachable server -> skip (with the URL), unless ``FHIR_REQUIRED=1`` (CI), where the
session fails instead. A ``HostNotAllowedError`` always fails the session.
Design: docs/regulatory/architecture.md section 4.1.9.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import FhirClientError, HostNotAllowedError

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _probe() -> str | None:
    """Return None if the server answers, else a reason; raise on a disallowed host."""
    settings = dataclasses.replace(FhirSettings.from_env(), timeout_s=5.0)
    try:
        with FhirClient(settings) as client:
            client.capabilities()
    except HostNotAllowedError as exc:
        raise pytest.UsageError(str(exc)) from exc
    except FhirClientError as exc:
        return f"FHIR server not reachable at {settings.base_url}: {exc}"
    except ValueError as exc:
        raise pytest.UsageError(f"invalid FHIR_BASE_URL: {exc}") from exc
    return None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    needing = [i for i in items if i.get_closest_marker("needs_fhir") is not None]
    if not needing:
        return
    reason = _probe()
    if reason is None:
        return
    if os.environ.get("FHIR_REQUIRED") == "1":
        raise pytest.UsageError(f"FHIR_REQUIRED=1 but {reason}")
    skip = pytest.mark.skip(reason=reason)
    for item in needing:
        item.add_marker(skip)


@pytest.fixture
def fhir_client() -> Iterator[FhirClient]:
    """Client on FHIR_BASE_URL (default http://localhost:8080/fhir)."""
    with FhirClient(FhirSettings.from_env()) as client:
        yield client


@pytest.fixture(scope="session")
def bundles_dir() -> Path:
    """Committed cohort folder ``<repo>/data/bundles``."""
    return _REPO_ROOT / "data" / "bundles"
