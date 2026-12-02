"""Package metadata stays consistent (docs/regulatory/sdp.md §4)."""

import tomllib
from pathlib import Path

import fhir_agent
import fhir_agent_eval

ROOT = Path(__file__).resolve().parents[2]


def test_packages_import_with_one_version() -> None:
    assert fhir_agent_eval.__version__ == fhir_agent.__version__


def test_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == fhir_agent.__version__
