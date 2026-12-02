"""System test for SRS-004 (load verification) against the local HAPI FHIR server.

Precondition ("empty server"): the test cannot empty the server (the client has no
delete and a reset is ``docker compose down``). It calls ``load_cohort``, which is
idempotent (fixed IDs, PUT), so it works both on a fresh server and on the one the CI
job ``integration`` loaded first. The equality check (not "at least") makes any
pre-existing extra resource fail the test, so a dirty server cannot pass silently.
Counts are expected from the test's own JSON count of ``data/bundles``.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.loader import load_cohort, verify_cohort
from fhir_agent.fhir.manifest import read_manifest

HEADERS = {"Accept": "application/fhir+json", "Content-Type": "application/fhir+json"}


def _own_counts(bundles_dir: Path) -> Counter[str]:
    total: Counter[str] = Counter()
    for path in sorted(bundles_dir.glob("*.json")):
        if path.name == "manifest.json":
            continue
        for entry in json.loads(path.read_text(encoding="utf-8")).get("entry", []):
            total[entry["resource"]["resourceType"]] += 1
    return total


def _find_resource(bundles_dir: Path, rtype: str) -> dict[str, Any]:
    for path in sorted(bundles_dir.glob("*.json")):
        if path.name == "manifest.json":
            continue
        for entry in json.loads(path.read_text(encoding="utf-8")).get("entry", []):
            if entry["resource"]["resourceType"] == rtype:
                resource: dict[str, Any] = entry["resource"]
                return resource
    raise AssertionError(f"no {rtype} in the cohort")


@pytest.mark.needs_fhir
@pytest.mark.requirement("SRS-004")
def test_verification_matches_manifest_then_detects_a_deleted_resource(
    fhir_client: FhirClient, bundles_dir: Path
) -> None:
    """Load, verify counts == manifest == own count; delete one Immunization; verify fails.

    The failure names exactly ``Immunization``. The resource is restored in ``finally``
    so later needs_fhir tests see the full cohort, and the restore is re-verified.
    """
    manifest = read_manifest(bundles_dir / "manifest.json")
    expected = _own_counts(bundles_dir)
    assert dict(manifest.resource_counts) == dict(expected)

    report = load_cohort(fhir_client, bundles_dir).verification
    assert report is not None
    assert report.ok, report.mismatched_types
    assert {c.resource_type: c.actual for c in report.counts} == dict(expected)

    victim = _find_resource(bundles_dir, "Immunization")
    url = f"{FhirSettings.from_env().base_url}/Immunization/{victim['id']}"
    try:
        with httpx.Client(timeout=60.0, headers=HEADERS) as raw:
            resp = raw.delete(url)
            assert resp.status_code in (200, 204), resp.text[:300]
        broken = verify_cohort(fhir_client, manifest)
        assert not broken.ok
        assert broken.mismatched_types == ("Immunization",)
        row = next(c for c in broken.counts if c.resource_type == "Immunization")
        assert (row.expected, row.actual) == (
            expected["Immunization"],
            expected["Immunization"] - 1,
        )
    finally:
        with httpx.Client(timeout=60.0, headers=HEADERS) as raw:
            raw.put(url, content=json.dumps(victim)).raise_for_status()
    assert verify_cohort(fhir_client, manifest).ok
