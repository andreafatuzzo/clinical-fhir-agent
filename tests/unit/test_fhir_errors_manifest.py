"""Unit tests of fhir.errors and fhir.manifest (SRS-001 helpers)."""

import datetime
import json
from pathlib import Path

import pytest

from fhir_agent.fhir.errors import (
    CohortError,
    CohortRejectedError,
    FhirClientError,
    FhirHttpError,
    FhirUnavailableError,
    FileProblem,
    HostNotAllowedError,
    LoadError,
    ManifestError,
    NormalizationError,
    ProblemKind,
)
from fhir_agent.fhir.manifest import (
    SYNTHETIC_MARKER,
    GeneratorInfo,
    build_manifest,
    count_resources,
    dump_json,
    has_synthetic_marker,
    manifest_to_bytes,
    read_manifest,
    sha256_bytes,
    sha256_file,
)


def test_error_hierarchy_and_messages() -> None:
    assert issubclass(HostNotAllowedError, FhirClientError)
    assert issubclass(FhirUnavailableError, FhirClientError)
    assert issubclass(FhirHttpError, FhirClientError)
    assert issubclass(ManifestError, CohortError)
    assert issubclass(NormalizationError, CohortError)
    assert "evil.example" in str(HostNotAllowedError("evil.example", ["hapi"]))
    assert HostNotAllowedError("h", []).host == "h"
    problem = FileProblem("a.json", ProblemKind.MISSING, "gone")
    rejected = CohortRejectedError((problem,))
    assert rejected.problems == (problem,)
    assert "a.json" in str(rejected)
    err = LoadError("b.json", RuntimeError("boom"))
    assert err.file == "b.json" and "b.json" in str(err)


def test_dump_json_is_deterministic_lf_utf8() -> None:
    data = dump_json({"b": 1, "a": "é"})
    assert data == '{\n  "b": 1,\n  "a": "é"\n}\n'.encode()
    assert b"\r" not in data


def test_sha256_helpers(tmp_path: Path) -> None:
    f = tmp_path / "x"
    f.write_bytes(b"abc")
    expected = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert sha256_bytes(b"abc") == expected == sha256_file(f)


def _bundle(*types: str) -> dict[str, object]:
    return {"resourceType": "Bundle", "entry": [{"resource": {"resourceType": t}} for t in types]}


def test_count_resources_ignores_bundle_and_sorts() -> None:
    assert count_resources(_bundle("Patient", "Condition", "Condition")) == {
        "Condition": 2,
        "Patient": 1,
    }
    assert list(count_resources(_bundle("Z", "A"))) == ["A", "Z"]


def test_has_synthetic_marker() -> None:
    marker = {"system": SYNTHETIC_MARKER["system"], "code": SYNTHETIC_MARKER["code"]}
    assert has_synthetic_marker({"meta": {"security": [marker]}})
    assert not has_synthetic_marker({})
    assert not has_synthetic_marker({"meta": {"security": [{"system": "x", "code": "HTEST"}]}})
    assert not has_synthetic_marker({"meta": {"security": "no"}})


def test_manifest_round_trip(tmp_path: Path) -> None:
    files = {
        "organizations.json": dump_json(_bundle("Organization")),
        "patient-1.json": dump_json(_bundle("Patient", "Condition")),
    }
    manifest = build_manifest(
        files,
        generator=GeneratorInfo("Synthea", "4.0.0", "ab" * 32),
        seed=1,
        clinician_seed=2,
        reference_date=datetime.date(2026, 12, 1),
        configuration={"population": 1},
    )
    assert manifest.resource_counts == {"Condition": 1, "Organization": 1, "Patient": 1}
    assert [b.file for b in manifest.bundles] == list(files)
    assert manifest.bundles[0].sha256 == sha256_bytes(files["organizations.json"])
    path = tmp_path / "manifest.json"
    path.write_bytes(manifest_to_bytes(manifest))
    assert read_manifest(path) == manifest
    assert manifest_to_bytes(read_manifest(path)) == path.read_bytes()


def test_read_manifest_errors(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match=r"missing.json"):
        read_manifest(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ManifestError, match="not valid JSON"):
        read_manifest(bad)
    manifest = build_manifest(
        {},
        generator=GeneratorInfo("S", "1", "x"),
        seed=1,
        clinician_seed=1,
        reference_date=datetime.date(2026, 1, 1),
        configuration={},
    )
    obj = json.loads(manifest_to_bytes(manifest))
    del obj["seed"]
    bad.write_text(json.dumps(obj))
    with pytest.raises(ManifestError, match="seed"):
        read_manifest(bad)
    obj["seed"] = "1"
    bad.write_text(json.dumps(obj))
    with pytest.raises(ManifestError, match="seed"):
        read_manifest(bad)
