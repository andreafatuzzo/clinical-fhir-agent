"""The committed system prompt and its reference date (SRS-017, SRS-023; architecture.md 4.4.6).

No function here reads the clock: today's date in the prompt is the cohort reference date.
"""

from __future__ import annotations

from datetime import date
from importlib import resources
from pathlib import Path
from typing import Final

from fhir_agent.fhir.manifest import read_manifest

REFERENCE_DATE_PLACEHOLDER: Final = "{{today}}"


def render_system_prompt(template: str, reference_date: date) -> str:
    """Replace the single date placeholder by the ISO reference date (SRS-023)."""
    if template.count(REFERENCE_DATE_PLACEHOLDER) != 1:
        raise ValueError(
            f"the prompt template must contain {REFERENCE_DATE_PLACEHOLDER} exactly once"
        )
    return template.replace(REFERENCE_DATE_PLACEHOLDER, reference_date.isoformat())


def load_system_prompt(reference_date: date) -> str:
    """Committed prompt (UTF-8, LF) rendered with the reference date (SRS-023)."""
    template = resources.files("fhir_agent.agent").joinpath("system_prompt.md").read_text("utf-8")
    return render_system_prompt(template, reference_date)


def reference_date_from_manifest(path: Path) -> date:
    """Reference date of the cohort manifest; ``ManifestError`` propagates (SRS-023)."""
    return read_manifest(path).reference_date
