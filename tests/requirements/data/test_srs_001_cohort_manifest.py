"""Requirement tests for SRS-001 (cohort manifest).

Independent oracle: SHA-256 digests and resource counts are computed here with
``hashlib`` and ``json`` over the committed files, never with the helpers of
``fhir_agent.fhir``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
BUNDLES_DIR = ROOT / "data" / "bundles"
MANIFEST_PATH = BUNDLES_DIR / "manifest.json"
SOUP_PATH = ROOT / "docs" / "regulatory" / "soup.md"
HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Cohort:
    manifest: dict[str, Any]
    files: tuple[str, ...]  # bundle file names present, excluding the manifest
    digests: dict[str, str]
    per_file_counts: dict[str, Counter[str]]
    total_counts: Counter[str]
    unmarked: int  # resources without the HTEST security label


@pytest.fixture(scope="module")
def cohort() -> Cohort:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    names = sorted(p.name for p in BUNDLES_DIR.iterdir() if p.name != "manifest.json")
    digests: dict[str, str] = {}
    per_file: dict[str, Counter[str]] = {}
    total: Counter[str] = Counter()
    unmarked = 0
    for name in names:
        raw = (BUNDLES_DIR / name).read_bytes()
        digests[name] = hashlib.sha256(raw).hexdigest()
        counts: Counter[str] = Counter()
        for entry in json.loads(raw).get("entry", []):
            res = entry["resource"]
            counts[res["resourceType"]] += 1
            tags = res.get("meta", {}).get("security", [])
            if not any(
                t.get("system") == "http://terminology.hl7.org/CodeSystem/v3-ActReason"
                and t.get("code") == "HTEST"
                for t in tags
            ):
                unmarked += 1
        per_file[name] = counts
        total.update(counts)
    return Cohort(manifest, tuple(names), digests, per_file, total, unmarked)


@pytest.mark.requirement("SRS-001")
def test_manifest_states_generator_seed_date_configuration(cohort: Cohort) -> None:
    """Part: generator name/version, seed, reference date, configuration.

    Input: committed manifest.json. Expected: generator Synthea with a version
    and a SHA-256 jar digest, integer seed, ISO reference date, and a
    non-empty generator configuration.
    """
    m = cohort.manifest
    assert m["generator"]["name"] == "Synthea"
    assert m["generator"]["version"]
    assert HEX64.match(m["generator"]["jar_sha256"])
    assert isinstance(m["seed"], int)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", m["reference_date"])
    assert m["configuration"]
    assert m["configuration"]["population"] > 0
    assert m["configuration"]["properties"]
    assert m["configuration"]["arguments"]


@pytest.mark.requirement("SRS-001")
def test_generator_version_matches_soup(cohort: Cohort) -> None:
    """Part: generator version. Cross-check with docs/regulatory/soup.md.

    Input: manifest generator version and the Synthea row of soup.md.
    Expected: the pinned SOUP version (vX.Y.Z) and jar digest equal the manifest.
    """
    soup = SOUP_PATH.read_text(encoding="utf-8")
    row = next(line for line in soup.splitlines() if line.startswith("| Synthea"))
    gen = cohort.manifest["generator"]
    assert f"v{gen['version']}" in row
    assert gen["jar_sha256"] in row


@pytest.mark.requirement("SRS-001")
def test_manifest_lists_exactly_the_bundle_files(cohort: Cohort) -> None:
    """Part: exact list of bundle files.

    Input: manifest.json and the directory data/bundles/. Expected: the listed
    file names (no duplicates) equal the JSON files present, manifest excluded,
    and nothing else is in the directory.
    """
    listed = [b["file"] for b in cohort.manifest["bundles"]]
    assert len(listed) == len(set(listed))
    assert sorted(listed) == list(cohort.files)
    assert all(n.endswith(".json") for n in cohort.files)
    assert len(listed) > 0


@pytest.mark.requirement("SRS-001")
def test_every_digest_matches_file_bytes(cohort: Cohort) -> None:
    """Part: SHA-256 of every bundle file.

    Input: each manifest entry. Expected: a 64-char lowercase hex digest equal
    to the SHA-256 computed here over the file bytes.
    """
    for b in cohort.manifest["bundles"]:
        assert HEX64.match(b["sha256"]), b["file"]
        assert b["sha256"] == cohort.digests[b["file"]], b["file"]


@pytest.mark.requirement("SRS-001")
def test_total_counts_match_independent_count(cohort: Cohort) -> None:
    """Part: number of resources of each FHIR type.

    Input: manifest resource_counts. Expected: equals, type by type (no extra,
    no missing, none zero), our count of entry resources over all bundles.
    """
    assert cohort.manifest["resource_counts"] == dict(cohort.total_counts)


@pytest.mark.requirement("SRS-001")
def test_per_bundle_counts_match_independent_count(cohort: Cohort) -> None:
    """Part: number of resources of each type, per bundle.

    Input: the resource_counts of each manifest bundle entry. Expected: equal to
    our per-file count, and their sum equals the top-level resource_counts.
    """
    summed: Counter[str] = Counter()
    for b in cohort.manifest["bundles"]:
        assert b["resource_counts"] == dict(cohort.per_file_counts[b["file"]]), b["file"]
        summed.update(b["resource_counts"])
    assert dict(summed) == cohort.manifest["resource_counts"]


@pytest.mark.requirement("SRS-002")
def test_every_resource_carries_htest_label(cohort: Cohort) -> None:
    """Synthetic-data intent (RC-001): the committed cohort satisfies the SRS-002 marker rule.

    Input: every resource of every bundle. Expected: meta.security contains the
    v3-ActReason HTEST coding.
    """
    assert cohort.unmarked == 0
