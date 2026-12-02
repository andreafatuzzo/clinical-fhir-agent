"""Unit tests of scripts/generate_cohort.py with a fake Synthea runner (SRS-001)."""

import hashlib
import importlib.util
import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "generate_cohort.py"
ORG = "11111111-1111-1111-1111-111111111111"
PRAC = "22222222-2222-2222-2222-222222222222"
PAT = "33333333-3333-3333-3333-333333333333"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("generate_cohort", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bundle(rtype: str, uid: str) -> str:
    return json.dumps(
        {
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": [{"fullUrl": f"urn:uuid:{uid}", "resource": {"resourceType": rtype}}],
        }
    )


def make_root(tmp_path: Path, population: int = 1, jar_ok: bool = True) -> Path:
    (tmp_path / "data/synthea").mkdir(parents=True)
    jar = tmp_path / "data/synthea/fake.jar"
    jar.write_bytes(b"jar")
    sha = hashlib.sha256(b"jar").hexdigest() if jar_ok else "0" * 64
    config = {
        "generator": {
            "name": "Synthea",
            "version": "4.0.0",
            "jar": "fake.jar",
            "jar_url": "https://example.test/fake.jar",
            "jar_sha256": sha,
        },
        "population": population,
        "seed": 5,
        "clinician_seed": 6,
        "reference_date": "2026-12-01",
        "properties": {"exporter.years_of_history": "10"},
    }
    (tmp_path / "data/synthea/cohort.json").write_text(json.dumps(config))
    return tmp_path


class Recorder:
    def __init__(self, java_rc: int = 0, synthea_rc: int = 0, java_missing: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.java_rc, self.synthea_rc, self.java_missing = java_rc, synthea_rc, java_missing

    def __call__(self, cmd: Sequence[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
        self.calls.append(list(cmd))
        if cmd[1] == "-version":
            if self.java_missing:
                raise FileNotFoundError("java")
            return subprocess.CompletedProcess(cmd, self.java_rc, "", "")
        if self.synthea_rc:
            return subprocess.CompletedProcess(
                cmd, self.synthea_rc, "", "\n".join(map(str, range(30)))
            )
        base = next(a for a in cmd if a.startswith("--exporter.baseDirectory="))
        fhir = Path(base.split("=", 1)[1]) / "fhir"
        fhir.mkdir(parents=True)
        (fhir / "hospitalInformation1.json").write_text(_bundle("Organization", ORG))
        (fhir / "practitionerInformation1.json").write_text(_bundle("Practitioner", PRAC))
        (fhir / "Jane_Doe.json").write_text(_bundle("Patient", PAT))
        assert kwargs["cwd"] == base.split("=", 1)[1].rstrip("/")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def run(root: Path, rec: Recorder, *flags: str) -> int:
    main: Callable[..., int] = load_script().main
    return main(list(flags), root=root, runner=rec)


def test_generate_writes_bundles_and_manifest(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    rec = Recorder()
    assert run(root, rec) == 0
    out = root / "data/bundles"
    names = sorted(p.name for p in out.iterdir())
    assert names == [
        "manifest.json",
        "organizations.json",
        f"patient-{PAT}.json",
        "practitioners.json",
    ]
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["configuration"]["arguments"] == [
        "-p", "1", "-s", "5", "-cs", "6", "-r", "20261201", "--exporter.years_of_history=10",
    ]  # fmt: skip
    assert manifest["resource_counts"] == {"Organization": 1, "Patient": 1, "Practitioner": 1}
    synthea_cmd = rec.calls[1]
    assert synthea_cmd[:2] == ["java", "-jar"]
    assert manifest["bundles"][0]["file"] == "organizations.json"


def test_regenerate_deletes_stale_and_check_is_identical(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    assert run(root, Recorder()) == 0
    (root / "data/bundles/stale.json").write_text("{}")
    assert run(root, Recorder(), "--check") == 7  # extra committed file
    (root / "data/bundles/stale.json").unlink()
    assert run(root, Recorder(), "--check") == 0


def test_check_detects_modified_and_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_root(tmp_path)
    assert run(root, Recorder()) == 0
    (root / "data/bundles/organizations.json").write_text("changed")
    (root / "data/bundles" / f"patient-{PAT}.json").unlink()
    assert run(root, Recorder(), "--check") == 7
    err = capsys.readouterr().err
    assert "organizations.json" in err and f"patient-{PAT}.json" in err
    assert (root / "data/bundles/organizations.json").read_text() == "changed"  # nothing written


def test_exit_3_jar_digest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_root(tmp_path, jar_ok=False)
    rec = Recorder()
    assert run(root, rec) == 3
    assert "https://example.test/fake.jar" in capsys.readouterr().err
    assert rec.calls == []


def test_exit_4_no_java(tmp_path: Path) -> None:
    assert run(make_root(tmp_path), Recorder(java_missing=True)) == 4
    assert run(make_root(tmp_path / "b"), Recorder(java_rc=1)) == 4


def test_exit_5_synthea_failure_prints_stderr_tail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(make_root(tmp_path), Recorder(synthea_rc=1)) == 5
    err = capsys.readouterr().err
    assert "29" in err and "\n9\n" not in err  # only the last 20 lines


def test_exit_6_wrong_patient_count(tmp_path: Path) -> None:
    root = make_root(tmp_path, population=2)
    assert run(root, Recorder()) == 6
    assert not (root / "data/bundles").exists()


def test_exit_6_normalization_error(tmp_path: Path) -> None:
    class Bad(Recorder):
        def __call__(self, cmd: Sequence[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
            result = super().__call__(cmd, **kwargs)
            if cmd[1] == "-jar":
                base = next(a for a in cmd if a.startswith("--exporter.baseDirectory="))
                (Path(base.split("=", 1)[1]) / "fhir" / "hospitalInformation2.json").write_text(
                    "{}"
                )
            return result

    assert run(make_root(tmp_path), Bad()) == 6


def test_exit_2_usage(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as info:
        run(make_root(tmp_path), Recorder(), "--bogus")
    assert info.value.code == 2
