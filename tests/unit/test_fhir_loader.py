"""Unit tests of loader preflight, load, verification and CLI (MockTransport, tmp_path)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import httpx
import pytest

from fhir_agent.fhir import loader
from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import CohortRejectedError, FhirUnavailableError, ProblemKind
from fhir_agent.fhir.manifest import (
    MANIFEST_FILE_NAME,
    SYNTHETIC_MARKER,
    GeneratorInfo,
    build_manifest,
    dump_json,
    manifest_to_bytes,
    read_manifest,
)


def _bundle(rtype: str, rid: str, marked: bool = True) -> dict[str, object]:
    res: dict[str, object] = {"resourceType": rtype, "id": rid}
    if marked:
        res["meta"] = {"security": [dict(SYNTHETIC_MARKER)]}
    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [{"resource": res, "request": {"method": "PUT", "url": f"{rtype}/{rid}"}}],
    }


def _write_cohort(root: Path, bundles: dict[str, dict[str, object]]) -> None:
    files = {name: dump_json(b) for name, b in bundles.items()}
    for name, data in files.items():
        (root / name).write_bytes(data)
    manifest = build_manifest(
        files,
        generator=GeneratorInfo("Synthea", "4.0.0", "0" * 64),
        seed=1,
        clinician_seed=1,
        reference_date=datetime.date(2026, 12, 1),
        configuration={},
    )
    (root / MANIFEST_FILE_NAME).write_bytes(manifest_to_bytes(manifest))


@pytest.fixture
def cohort(tmp_path: Path) -> Path:
    _write_cohort(
        tmp_path,
        {"a.json": _bundle("Organization", "o1"), "b.json": _bundle("Patient", "p1")},
    )
    return tmp_path


class Server:
    def __init__(self, totals: dict[str, int] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.totals = totals or {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.method == "POST":
            return httpx.Response(200, json={"resourceType": "Bundle"})
        if "_summary=count" in str(req.url):
            rtype = req.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"resourceType": "Bundle", "total": self.totals[rtype]})
        return httpx.Response(200, json={"resourceType": "CapabilityStatement"})

    def client(self) -> FhirClient:
        return FhirClient(FhirSettings(), transport=httpx.MockTransport(self))


def test_clean_cohort_loads_in_manifest_order_and_verifies(cohort: Path) -> None:
    server = Server({"Organization": 1, "Patient": 1})
    with server.client() as c:
        report = loader.load_cohort(c, cohort)
    posts = [r for r in server.requests if r.method == "POST"]
    assert len(posts) == 2
    assert b"Organization" in posts[0].content and b"Patient" in posts[1].content
    assert report.loaded == ("a.json", "b.json")
    assert report.verification is not None and report.verification.ok


def test_problems_all_reported_and_nothing_sent(cohort: Path) -> None:
    (cohort / "b.json").write_bytes(dump_json(_bundle("Patient", "p1", marked=False)))
    (cohort / "extra.json").write_text("{}")
    (cohort / "a.json").write_text("not json")
    server = Server()
    with server.client() as c, pytest.raises(CohortRejectedError) as info:
        loader.load_cohort(c, cohort)
    kinds = {(p.file, p.kind) for p in info.value.problems}
    assert ("a.json", ProblemKind.DIGEST_MISMATCH) in kinds
    assert ("a.json", ProblemKind.INVALID_BUNDLE) in kinds
    assert ("b.json", ProblemKind.DIGEST_MISMATCH) in kinds
    assert ("b.json", ProblemKind.NOT_SYNTHETIC) in kinds
    assert ("extra.json", ProblemKind.UNLISTED) in kinds
    assert server.requests == []


def test_missing_and_bad_request(cohort: Path) -> None:
    (cohort / "a.json").unlink()
    bad = _bundle("Patient", "p1")
    bad["entry"][0]["request"] = {"method": "POST", "url": "Patient"}  # type: ignore[index]
    (cohort / "b.json").write_bytes(dump_json(bad))
    problems = loader.check_cohort(cohort, read_manifest(cohort / MANIFEST_FILE_NAME))
    kinds = {(p.file, p.kind) for p in problems}
    assert ("a.json", ProblemKind.MISSING) in kinds
    assert ("b.json", ProblemKind.INVALID_BUNDLE) in kinds
    assert list(problems) == sorted(problems, key=lambda p: (p.file, p.kind.value))


def test_verify_equality_not_at_least(cohort: Path) -> None:
    manifest = read_manifest(cohort / MANIFEST_FILE_NAME)
    server = Server({"Organization": 1, "Patient": 3})
    with server.client() as c:
        report = loader.verify_cohort(c, manifest)
    assert not report.ok
    assert report.mismatched_types == ("Patient",)
    assert len([r for r in server.requests]) == 2  # all types queried


def test_wait_for_server_retries_then_gives_up() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={})

    now = [0.0]
    c = FhirClient(FhirSettings(), transport=httpx.MockTransport(handler))
    loader.wait_for_server(
        c, 100, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0]
    )
    assert calls["n"] == 3

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    c2 = FhirClient(FhirSettings(), transport=httpx.MockTransport(down))
    with pytest.raises(FhirUnavailableError):
        loader.wait_for_server(
            c2, 10, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0]
        )


def test_cli_exit_codes(cohort: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = str(cohort)
    assert loader.main(["check", "--bundles-dir", d]) == 0
    server = Server({"Organization": 1, "Patient": 1})
    assert loader.main(["load", "--bundles-dir", d], client_factory=server.client) == 0
    out = capsys.readouterr().out
    assert "Patient expected=1 actual=1 OK" in out
    bad = Server({"Organization": 1, "Patient": 0})
    assert loader.main(["verify", "--bundles-dir", d], client_factory=bad.client) == 6
    assert "MISMATCH" in capsys.readouterr().out

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x")

    def factory() -> FhirClient:
        return FhirClient(FhirSettings(), transport=httpx.MockTransport(down))

    assert loader.main(["verify", "--bundles-dir", d], client_factory=factory) == 5

    def other_host() -> FhirClient:
        return FhirClient(FhirSettings(base_url="http://example.org/fhir"))

    assert loader.main(["verify", "--bundles-dir", d], client_factory=other_host) == 4

    (cohort / "x.json").write_text("{}")
    assert loader.main(["check", "--bundles-dir", d]) == 3
    assert "REJECTED x.json UNLISTED" in capsys.readouterr().err
    assert loader.main(["check", "--bundles-dir", str(cohort / "none")]) == 3
    with pytest.raises(SystemExit) as exit_info:
        loader.main(["bogus"])
    assert exit_info.value.code == 2


@pytest.mark.xfail(
    strict=True,
    reason="organizations.json and practitioners.json are Bundle type batch (Synthea), "
    "not transaction: design gap N3 vs 4.1.4, awaiting decision",
)
def test_committed_cohort_passes_preflight() -> None:
    root = Path(__file__).resolve().parents[2] / "data" / "bundles"
    manifest = read_manifest(root / MANIFEST_FILE_NAME)
    assert loader.check_cohort(root, manifest) == ()
    assert json.loads((root / MANIFEST_FILE_NAME).read_bytes())["bundles"]
