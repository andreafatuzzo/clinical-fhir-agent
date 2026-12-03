"""Loading of the committed system prompt (SRS-017; architecture.md section 4.3.13)."""

from __future__ import annotations

from importlib import resources


def load_system_prompt() -> str:
    """Prompt text as committed (UTF-8, LF); its digest is in every run record."""
    return resources.files("fhir_agent.agent").joinpath("system_prompt.md").read_text("utf-8")
