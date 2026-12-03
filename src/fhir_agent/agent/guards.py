"""One patient per run (SRS-015, section 4.3.9) and retrieved references (SRS-013, 4.3.7)."""

from __future__ import annotations

import json
from typing import Final

from fhir_agent.llm.types import JsonObject
from fhir_agent.tools.scope import InvalidArgumentError, validate_patient_id

# A tool is patient-scoped unless listed here: a tool added later is scoped (fail closed).
UNSCOPED_TOOLS: Final = frozenset({"search_patients", "check_interaction", "submit_answer"})


class PatientBinding:
    """Binds a run to the first patient id it asks for (SRS-015)."""

    def __init__(self) -> None:
        self.bound: str | None = None

    def check(self, tool: str, arguments: JsonObject) -> str | None:
        """None when allowed (binds if unbound); otherwise the error detail."""
        if tool in UNSCOPED_TOOLS:
            return None
        try:
            requested = validate_patient_id(arguments.get("patient_id"))
        except InvalidArgumentError:
            return None  # sent unchanged; the tool layer rejects it and returns no data
        if self.bound is None:
            self.bound = requested
            return None
        if requested != self.bound:
            return (
                f"this run is bound to patient {self.bound}; calls for another patient are refused"
            )
        return None


def references_in_result(text: str) -> frozenset[str]:
    """References whose content the model received (SRS-013, section 4.3.7)."""
    try:
        body = json.loads(text)
    except ValueError:
        return frozenset()
    if not isinstance(body, dict) or body.get("status") != "ok":
        return frozenset()
    items = body.get("items")
    if not isinstance(items, list):
        return frozenset()
    found: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        ref = item.get("reference")
        if isinstance(ref, str):
            found.add(ref)
        resolved = item.get("resolvedMedication")
        if isinstance(resolved, dict) and isinstance(resolved.get("reference"), str):
            found.add(resolved["reference"])
    return frozenset(found)
