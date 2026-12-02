"""Unit tests of scripts/traceability.py on small synthetic repositories."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "traceability.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("traceability", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


tr = _load()

SRS = """# SRS

### SRS-001: Load bundles

**Software item:** data
**Milestone:** M0
**Statement:** The software shall load.
**Verification level:** Requirement
**Risk controls:** RC-001

### SRS-002: Report

**Software item:** eval
**Milestone:** M0
**Verification level:** System
**Risk controls:** none
"""
RISK = "# Risk\n\n| HAZ-001 | Real data |\n\n### RC-001: Provenance check\n"
OPS = (
    "# OPs\n\n| ID | Open point | Refs | Opened | Target | Status |\n|---|---|---|---|---|---|\n"
    "| OP-001 | Pick size | SRS-001 | 2026-12-02 | M0 | Open |\n"
)
MILESTONES = "| Milestone | Name |\n|---|---|\n| M0 | Foundations |\n"


def make_repo(tmp_path: Path, srs: str = SRS, ops: str = OPS) -> Path:
    reg = tmp_path / "docs" / "regulatory"
    reg.mkdir(parents=True)
    (reg / "srs.md").write_text(srs, encoding="utf-8")
    (reg / "risk-analysis.md").write_text(RISK, encoding="utf-8")
    (reg / "open-points.md").write_text(ops, encoding="utf-8")
    (reg / "milestones.md").write_text(MILESTONES, encoding="utf-8")
    for d in ("src/pkg", "tests/requirements", "tests/system", "tests/unit"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def write(root: Path, rel: str, text: str) -> None:
    (root / rel).write_text(text, encoding="utf-8")


# IDs that must stay undefined are built at run time: a literal one would fail the real check.
UNDEF_A, UNDEF_B, UNDEF_C = ("SRS" + "-" + n for n in ("099", "077", "050"))

MARKED = 'import pytest\n\n@pytest.mark.requirement("{id}")\ndef test_x() -> None:\n    pass\n'


def test_parse_srs_fields() -> None:
    reqs = tr.parse_srs(SRS)
    assert list(reqs) == ["SRS-001", "SRS-002"]
    assert reqs["SRS-001"].item == "data"
    assert reqs["SRS-001"].milestone == "M0"
    assert reqs["SRS-001"].level == "Requirement"
    assert reqs["SRS-001"].risk_controls == ["RC-001"]
    assert reqs["SRS-002"].risk_controls == []


def test_clean_repo_generates_then_checks(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    write(root, "src/pkg/load.py", '"""Implements SRS-001."""\n')
    write(root, "tests/requirements/test_load.py", MARKED.format(id="SRS-001"))
    assert tr.main([], root=root) == 0
    matrix = (root / "docs/regulatory/traceability.md").read_text(encoding="utf-8")
    assert "`src/pkg/load.py`" in matrix
    assert "`tests/requirements/test_load.py`" in matrix
    assert "| RC-001 | OP-001 |" in matrix
    assert tr.main(["--check"], root=root) == 0


def test_stale_matrix_fails_check(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    assert tr.main([], root=root) == 0
    write(root, "src/pkg/load.py", "# SRS-001\n")
    write(root, "tests/requirements/test_load.py", MARKED.format(id="SRS-001"))
    assert tr.main(["--check"], root=root) == 1


def test_missing_matrix_fails_check(tmp_path: Path) -> None:
    assert tr.main(["--check"], root=make_repo(tmp_path)) == 1


@pytest.mark.parametrize(
    ("rel", "text", "message"),
    [
        ("src/pkg/a.py", "# SRS-001\n", "no verifying test"),
        ("src/pkg/a.py", f"# {UNDEF_A}\n", f"undefined ID {UNDEF_A}"),
        ("tests/unit/test_a.py", MARKED.format(id="SRS-001"), "outside tests/requirements"),
        (
            "tests/system/test_a.py",
            MARKED.format(id="SRS-001"),
            "expected under tests/requirements/",
        ),
        ("tests/requirements/test_a.py", MARKED.format(id=UNDEF_B), f"undefined {UNDEF_B}"),
    ],
)
def test_check_errors(tmp_path: Path, rel: str, text: str, message: str) -> None:
    root = make_repo(tmp_path)
    write(root, rel, text)
    model = tr.build(root)
    assert any(message in e for e in model.errors), model.errors


def test_open_point_citing_unknown_id_fails(tmp_path: Path) -> None:
    root = make_repo(tmp_path, ops=OPS.replace("| SRS-001 |", f"| {UNDEF_C} |"))
    assert any(f"undefined ID {UNDEF_C}" in e for e in tr.build(root).errors)


def test_unknown_milestone_and_item_fail(tmp_path: Path) -> None:
    srs = SRS.replace("**Milestone:** M0", "**Milestone:** M9", 1).replace(
        "**Software item:** data", "**Software item:** ui"
    )
    errors = tr.build(make_repo(tmp_path, srs=srs)).errors
    assert any("milestone 'M9'" in e for e in errors)
    assert any("software item 'ui'" in e for e in errors)


@pytest.mark.parametrize("status", ["| Closed |", "| Closed | Decided: 50 patients |"])
def test_closed_open_point_not_listed(tmp_path: Path, status: str) -> None:
    root = make_repo(tmp_path, ops=OPS.replace("| Open |", status))
    assert "OP-001" not in tr.render(tr.build(root))


def test_marker_on_class_and_pytestmark(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    write(
        root,
        "tests/system/test_b.py",
        'import pytest\n\npytestmark = pytest.mark.requirement("SRS-002")\n',
    )
    write(
        root,
        "tests/requirements/test_c.py",
        'import pytest\n\n@pytest.mark.requirement("SRS-001")\nclass TestC:\n    pass\n',
    )
    model = tr.build(root)
    assert model.errors == []
    assert model.verified["SRS-002"] == {"tests/system/test_b.py"}
    assert model.verified["SRS-001"] == {"tests/requirements/test_c.py"}
