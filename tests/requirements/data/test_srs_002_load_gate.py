"""Requirement tests for SRS-002 (load only manifest-listed, marked, unaltered bundles).

Cohorts are tiny hand-built folders in ``tmp_path``; the client runs on an
``httpx.MockTransport`` that records every request, so "no bundle is loaded" is
asserted as "no request was sent at all". Digests are computed here with ``hashlib``.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import CohortRejectedError, FileProblem, ProblemKind
from fhir_agent.fhir.loader import check_cohort, load_cohort
from fhir_agent.fhir.manifest import GeneratorInfo, build_manifest, manifest_to_bytes, read_manifest

ROOT = Path(__file__).resolve().parents[3]
MARKER = {
    "system": "http://terminology.hl7.org/CodeSystem/v3-ActReason",
    "code": "HTEST",
}


def _resource(rtype: str, rid: str, *, marked: bool = True) -> dict[str, Any]:
    res: dict[str, Any] = {"resourceType": rtype, "id": rid}
    if marked:
        res["meta"] = {"security": [dict(MARKER)]}
    return res


def _bundle(*resources: dict[str, Any]) -> bytes:
    entries = [
        {
            "resource": r,
            "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"},
        }
        for r in resources
    ]
    doc = {"resourceType": "Bundle", "type": "transaction", "entry": entries}
    return (json.dumps(doc, indent=2) + "\n").encode()


FILES: dict[str, bytes] = {
    "a.json": _bundle(_resource("Patient", "p1"), _resource("Condition", "c1")),
    "b.json": _bundle(_resource("Patient", "p2")),
}


def _write_cohort(folder: Path, files: dict[str, bytes]) -> None:
    """Write files and a manifest built from ``files`` (so digests match them)."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    manifest = build_manifest(
        files,
        generator=GeneratorInfo("synthea", "0", "0" * 64),
        seed=1,
        clinician_seed=1,
        reference_date=datetime.date(2026, 1, 1),
        configuration={},
    )
    (folder / "manifest.json").write_bytes(manifest_to_bytes(manifest))


class Recorder:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"resourceType": "Bundle", "total": 0})
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response"})


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def client(recorder: Recorder) -> FhirClient:
    return FhirClient(
        FhirSettings(base_url="http://localhost:8080/fhir"),
        transport=httpx.MockTransport(recorder),
    )


def _rejected(client: FhirClient, folder: Path) -> CohortRejectedError:
    with pytest.raises(CohortRejectedError) as info:
        load_cohort(client, folder, verify=False)
    return info.value


@pytest.mark.requirement("SRS-002")
def test_clean_cohort_loads_one_post_per_bundle_in_manifest_order(
    tmp_path: Path, client: FhirClient, recorder: Recorder
) -> None:
    """A clean cohort: preflight finds nothing; one POST per bundle, bodies equal the files."""
    _write_cohort(tmp_path, FILES)
    assert check_cohort(tmp_path, read_manifest(tmp_path / "manifest.json")) == ()
    report = load_cohort(client, tmp_path, verify=False)
    assert report.loaded == ("a.json", "b.json")
    posts = [r for r in recorder.requests if r.method == "POST"]
    assert len(posts) == 2
    assert [
        hashlib.sha256(json.dumps(json.loads(r.content)).encode()).hexdigest() for r in posts
    ] == [hashlib.sha256(json.dumps(json.loads(FILES[n])).encode()).hexdigest() for n in FILES]


@pytest.mark.requirement("SRS-002")
def test_modified_bundle_sends_nothing_and_is_reported(
    tmp_path: Path, client: FhirClient, recorder: Recorder
) -> None:
    """Manifest built, then b.json altered after the fact: no request, b.json DIGEST_MISMATCH."""
    _write_cohort(tmp_path, FILES)
    altered = _bundle(_resource("Patient", "p2"), _resource("Patient", "extra"))
    (tmp_path / "b.json").write_bytes(altered)
    problems = _rejected(client, tmp_path).problems
    assert recorder.requests == []
    assert any(p.file == "b.json" and p.kind is ProblemKind.DIGEST_MISMATCH for p in problems)
    assert not any(p.file == "a.json" for p in problems)


@pytest.mark.requirement("SRS-002")
def test_unlisted_bundle_sends_nothing_and_is_reported(
    tmp_path: Path, client: FhirClient, recorder: Recorder
) -> None:
    """An extra, well-formed, marked file not in the manifest: no request, file UNLISTED."""
    _write_cohort(tmp_path, FILES)
    (tmp_path / "extra.json").write_bytes(_bundle(_resource("Patient", "p9")))
    problems = _rejected(client, tmp_path).problems
    assert recorder.requests == []
    assert [(p.file, p.kind) for p in problems] == [("extra.json", ProblemKind.UNLISTED)]


@pytest.mark.requirement("SRS-002")
def test_resource_without_marker_sends_nothing_and_is_reported(
    tmp_path: Path, client: FhirClient, recorder: Recorder
) -> None:
    """One unmarked resource, manifest digest consistent: only NOT_SYNTHETIC, no request."""
    files = {
        **FILES,
        "b.json": _bundle(_resource("Patient", "p2"), _resource("Patient", "real", marked=False)),
    }
    _write_cohort(tmp_path, files)
    problems = _rejected(client, tmp_path).problems
    assert recorder.requests == []
    assert [(p.file, p.kind) for p in problems] == [("b.json", ProblemKind.NOT_SYNTHETIC)]
    assert "Patient/real" in problems[0].detail


@pytest.mark.requirement("SRS-002")
def test_marker_with_wrong_code_or_system_is_not_a_marker(
    tmp_path: Path, client: FhirClient, recorder: Recorder
) -> None:
    """A security label with another code, or HTEST in another system, does not count."""
    for bad in ({**MARKER, "code": "HLOCK"}, {**MARKER, "system": "http://example.org/x"}):
        res = _resource("Patient", "p3", marked=False)
        res["meta"] = {"security": [bad]}
        folder = tmp_path / str(bad["code"]) / hashlib.md5(str(bad).encode()).hexdigest()
        _write_cohort(folder, {"a.json": _bundle(res)})
        problems = _rejected(client, folder).problems
        assert [p.kind for p in problems] == [ProblemKind.NOT_SYNTHETIC]
    assert recorder.requests == []


@pytest.mark.requirement("SRS-002")
def test_every_failing_file_is_reported_not_only_the_first(
    tmp_path: Path, client: FhirClient, recorder: Recorder
) -> None:
    """Three problems in three files at once: all reported, nothing sent."""
    _write_cohort(tmp_path, FILES)
    (tmp_path / "a.json").write_bytes(b"{}\n")  # modified
    (tmp_path / "zz.json").write_bytes(b"{}\n")  # unlisted
    (tmp_path / "b.json").unlink()  # listed but missing
    problems = _rejected(client, tmp_path).problems
    assert recorder.requests == []
    kinds = {(p.file, p.kind) for p in problems}
    assert ("a.json", ProblemKind.DIGEST_MISMATCH) in kinds
    assert ("zz.json", ProblemKind.UNLISTED) in kinds
    assert ("b.json", ProblemKind.MISSING) in kinds


@pytest.mark.requirement("SRS-002")
def test_rejection_message_names_the_failing_file(tmp_path: Path, client: FhirClient) -> None:
    """The raised error's text names the failing file."""
    _write_cohort(tmp_path, FILES)
    (tmp_path / "b.json").write_bytes(b"not json")
    assert "b.json" in str(_rejected(client, tmp_path))


@pytest.mark.requirement("SRS-002")
def test_failure_in_last_bundle_still_sends_nothing(
    tmp_path: Path, client: FhirClient, recorder: Recorder
) -> None:
    """All-or-nothing: the bad file is the last one, yet the good first bundle is not sent."""
    files = {
        "a.json": FILES["a.json"],
        "b.json": FILES["b.json"],
        "c.json": _bundle(_resource("Patient", "p3", marked=False)),
    }
    _write_cohort(tmp_path, files)
    _rejected(client, tmp_path)
    assert recorder.requests == []


@pytest.mark.requirement("SRS-002")
def test_committed_cohort_passes_preflight(bundles_dir: Path) -> None:
    """The committed data/bundles has no preflight problem (clean cohort, real files)."""
    manifest = read_manifest(bundles_dir / "manifest.json")
    problems: tuple[FileProblem, ...] = check_cohort(bundles_dir, manifest)
    assert problems == ()
