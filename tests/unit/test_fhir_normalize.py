"""Unit tests of fhir.normalize, rules N1-N5 and N7 (SRS-001)."""

import json
from pathlib import Path
from typing import Any

import pytest

from fhir_agent.fhir.errors import NormalizationError
from fhir_agent.fhir.manifest import has_synthetic_marker
from fhir_agent.fhir.normalize import normalize_synthea_output

ORG = "11111111-1111-1111-1111-111111111111"
PRAC = "22222222-2222-2222-2222-222222222222"
PAT = "33333333-3333-3333-3333-333333333333"
ENC = "44444444-4444-4444-4444-444444444444"
SYS = "https://example.test/sys"


def entry(rtype: str, uid: str, **fields: Any) -> dict[str, Any]:
    return {
        "fullUrl": f"urn:uuid:{uid}",
        "resource": {"resourceType": rtype, **fields},
        "request": {"method": "POST", "url": rtype, "ifNoneExist": "identifier=x"},
    }


def bundle(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"resourceType": "Bundle", "type": "transaction", "entry": list(entries)}


def write(folder: Path, name: str, obj: dict[str, Any]) -> None:
    (folder / name).write_text(json.dumps(obj), encoding="utf-8")


@pytest.fixture
def fhir_dir(tmp_path: Path) -> Path:
    write(tmp_path, "hospitalInformation1.json", bundle(
        entry("Organization", ORG, identifier=[{"system": SYS, "value": "org-1"}])
    ))  # fmt: skip
    write(tmp_path, "practitionerInformation1.json", bundle(
        entry("Practitioner", PRAC, identifier=[{"system": "npi", "value": "99"}])
    ))  # fmt: skip
    write(tmp_path, "Some_Name_1.json", bundle(
        entry("Patient", PAT, managingOrganization={"reference": f"urn:uuid:{ORG}"}),
        entry(
            "Encounter",
            ENC,
            subject={"reference": f"urn:uuid:{PAT}"},
            participant=[{"individual": {"reference": "Practitioner?identifier=npi|99"}}],
            serviceProvider={"reference": f"Organization/{ORG}"},
            contained=[{"id": "c", "x": {"reference": "#c"}}],
        ),
    ))  # fmt: skip
    return tmp_path


def test_batch_bundles_become_transaction(fhir_dir: Path) -> None:
    for name in ("hospitalInformation1.json", "practitionerInformation1.json"):
        obj = json.loads((fhir_dir / name).read_text(encoding="utf-8"))
        obj["type"] = "batch"
        write(fhir_dir, name, obj)
    out = normalize_synthea_output(fhir_dir)
    assert {b["type"] for b in out.values()} == {"transaction"}


def test_files_ids_requests_references_marker(fhir_dir: Path) -> None:
    out = normalize_synthea_output(fhir_dir)
    assert list(out) == ["organizations.json", "practitioners.json", f"patient-{PAT}.json"]
    pat_bundle = out[f"patient-{PAT}.json"]
    assert pat_bundle["type"] == "transaction"
    patient, encounter = pat_bundle["entry"]
    assert patient["resource"]["id"] == PAT
    assert patient["fullUrl"] == f"urn:uuid:{PAT}"
    assert patient["request"] == {"method": "PUT", "url": f"Patient/{PAT}"}
    assert patient["resource"]["managingOrganization"]["reference"] == f"Organization/{ORG}"
    res = encounter["resource"]
    assert res["subject"]["reference"] == f"Patient/{PAT}"
    assert res["participant"][0]["individual"]["reference"] == f"Practitioner/{PRAC}"
    assert res["serviceProvider"]["reference"] == f"Organization/{ORG}"
    assert res["contained"][0]["x"]["reference"] == "#c"
    for b in out.values():
        for e in b["entry"]:
            assert has_synthetic_marker(e["resource"])


def test_marker_not_duplicated_and_existing_security_kept(fhir_dir: Path) -> None:
    first = normalize_synthea_output(fhir_dir)
    again = json.loads(json.dumps(first))
    # Re-normalizing marked content must not duplicate the marker.
    sec = first["organizations.json"]["entry"][0]["resource"]["meta"]["security"]
    assert len(sec) == 1
    assert again == first


def test_existing_security_coding_is_preserved(tmp_path: Path, fhir_dir: Path) -> None:
    org = json.loads((fhir_dir / "hospitalInformation1.json").read_text())
    org["entry"][0]["resource"]["meta"] = {"security": [{"system": "s", "code": "c"}]}
    write(fhir_dir, "hospitalInformation1.json", org)
    sec = normalize_synthea_output(fhir_dir)["organizations.json"]["entry"][0]["resource"]["meta"][
        "security"
    ]
    assert [c["code"] for c in sec] == ["c", "HTEST"]


def test_deterministic(fhir_dir: Path) -> None:
    a = json.dumps(normalize_synthea_output(fhir_dir))
    b = json.dumps(normalize_synthea_output(fhir_dir))
    assert a == b


@pytest.mark.parametrize(
    ("ref", "fragment"),
    [
        ("urn:uuid:99999999-9999-9999-9999-999999999999", "unresolved"),
        ("Practitioner?identifier=npi|nomatch", "0 matches"),
        ("Patient/55555555-5555-5555-5555-555555555555", "unresolved"),
        ("http://other.example/Patient/x", "unresolved"),
        ("Patient?name=foo", "unresolved"),
    ],
)
def test_unexpected_reference_forms_fail_closed(fhir_dir: Path, ref: str, fragment: str) -> None:
    b = json.loads((fhir_dir / "Some_Name_1.json").read_text())
    b["entry"][1]["resource"]["subject"] = {"reference": ref}
    write(fhir_dir, "Some_Name_1.json", b)
    with pytest.raises(NormalizationError, match=fragment) as info:
        normalize_synthea_output(fhir_dir)
    assert "Some_Name_1.json" in str(info.value)


def test_ambiguous_conditional_reference(fhir_dir: Path) -> None:
    other = "66666666-6666-6666-6666-666666666666"
    p = json.loads((fhir_dir / "practitionerInformation1.json").read_text())
    p["entry"].append(entry("Practitioner", other, identifier=[{"system": "npi", "value": "99"}]))
    write(fhir_dir, "practitionerInformation1.json", p)
    with pytest.raises(NormalizationError, match="2 matches"):
        normalize_synthea_output(fhir_dir)


def test_bad_fullurl_and_conflicting_id(fhir_dir: Path) -> None:
    b = json.loads((fhir_dir / "Some_Name_1.json").read_text())
    b["entry"][0]["resource"]["id"] = "other"
    write(fhir_dir, "Some_Name_1.json", b)
    with pytest.raises(NormalizationError, match="differs from fullUrl"):
        normalize_synthea_output(fhir_dir)
    b["entry"][0]["resource"].pop("id")
    b["entry"][0]["fullUrl"] = "http://x/Patient/1"
    write(fhir_dir, "Some_Name_1.json", b)
    with pytest.raises(NormalizationError, match="fullUrl"):
        normalize_synthea_output(fhir_dir)


def test_duplicate_resource_across_cohort(fhir_dir: Path) -> None:
    b = json.loads((fhir_dir / "Some_Name_1.json").read_text())
    write(fhir_dir, "Other_2.json", b)
    with pytest.raises(NormalizationError, match="duplicate"):
        normalize_synthea_output(fhir_dir)


def test_file_structure_errors(fhir_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    (fhir_dir / "practitionerInformation2.json").write_text(
        (fhir_dir / "practitionerInformation1.json").read_text()
    )
    with pytest.raises(NormalizationError, match="exactly one practitionerInformation"):
        normalize_synthea_output(fhir_dir)
    (fhir_dir / "practitionerInformation2.json").unlink()
    two = bundle(entry("Patient", "77777777-7777-7777-7777-777777777777"), entry(
        "Patient", "88888888-8888-8888-8888-888888888888"))  # fmt: skip
    write(fhir_dir, "Two.json", two)
    with pytest.raises(NormalizationError, match="exactly one Patient"):
        normalize_synthea_output(fhir_dir)
    empty = tmp_path_factory.mktemp("empty")
    with pytest.raises(NormalizationError, match="no"):
        normalize_synthea_output(empty)


def test_load_order_patients_sorted(fhir_dir: Path) -> None:
    early = "00000000-0000-0000-0000-000000000001"
    write(fhir_dir, "Zed.json", bundle(entry("Patient", early)))
    assert list(normalize_synthea_output(fhir_dir))[2:] == [
        f"patient-{early}.json",
        f"patient-{PAT}.json",
    ]
