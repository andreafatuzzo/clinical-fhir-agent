"""Pure tools layer over a read-only FHIR interface (architecture.md section 4.2).

Nothing in this package imports the MCP SDK.
"""

from typing import Final

from fhir_agent.tools.project import ELEMENTS

# Resource types a tool can return as an item or resolved reference (SRS-019): the keys of
# the element table plus the resolved Medication and the curated Interaction entry.
REFERENCE_TYPES: Final[frozenset[str]] = frozenset({*ELEMENTS, "Medication", "Interaction"})
