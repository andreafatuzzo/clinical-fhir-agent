"""``check_interaction``: lookup in the curated table (SRS-016, SRS-005).

Architecture.md section 4.3.11. The function has no FHIR reader, so no FHIR request is
possible. An unlisted pair is an ``ok`` result without items whose notice says that the
table lists only selected pairs, never that the drugs do not interact (HAZ-009).
"""

from __future__ import annotations

from typing import Final

from fhir_agent.interactions.table import (
    InteractionTable,
    ingredients_of,
    lookup,
)
from fhir_agent.tools.result import ErrorCause, ToolError, ToolResult

INTERACTION_LIMIT: Final = 50
_MAX_CHARS: Final = 200


def _invalid(detail: str) -> ToolResult:
    error = ToolError(ErrorCause.INVALID_ARGUMENT, detail)
    return ToolResult("check_interaction", None, {}, (), None, INTERACTION_LIMIT, error=error)


def _no_entry(table: InteractionTable, drug_a: str, drug_b: str) -> str:
    text = (
        f'no entry in the curated table (version {table.table_version}) for "{drug_a}" and '
        f'"{drug_b}". This does not mean that the drugs do not interact: the table lists only '
        "selected pairs."
    )
    for drug in (drug_a, drug_b):
        if not ingredients_of(table, drug):
            text += f' "{drug}" matches no ingredient of the table.'
    return text


def check_interaction(table: InteractionTable, drug_a: object, drug_b: object) -> ToolResult:
    """Return the curated entries for two drugs, in either order (SRS-016)."""
    for name, value in (("drug_a", drug_a), ("drug_b", drug_b)):
        if not isinstance(value, str) or not value.strip() or len(value) > _MAX_CHARS:
            return _invalid(f"{name} must be a non-blank string of at most {_MAX_CHARS} characters")
    assert isinstance(drug_a, str) and isinstance(drug_b, str)
    hits = lookup(table, drug_a, drug_b)
    in_a = ingredients_of(table, drug_a)
    in_b = ingredients_of(table, drug_b)
    items = []
    for e in hits[:INTERACTION_LIMIT]:
        src = table.sources[e.source]
        side_a = in_a & (e.drug_a.ingredients | e.drug_b.ingredients)
        side_b = in_b & (e.drug_a.ingredients | e.drug_b.ingredients)
        items.append(
            {
                "reference": f"Interaction/{e.id}",
                "id": e.id,
                "drug_a": e.drug_a.label,
                "drug_b": e.drug_b.label,
                "matched_ingredients": [min(side_a), min(side_b)],
                "interaction": e.interaction,
                "severity": e.severity,
                "source": {
                    "citation": src.citation,
                    "location": e.source_location,
                    "url": src.url,
                },
                "table_version": table.table_version,
            }
        )
    if hits:
        noun = "entry" if len(hits) == 1 else "entries"
        notice = (
            f"{len(hits)} {noun} in the curated table (version {table.table_version}); report "
            "each interaction with its severity and source, and cite its reference."
        )
    else:
        notice = _no_entry(table, drug_a, drug_b)
    return ToolResult(
        "check_interaction",
        None,
        {"drug_a": drug_a, "drug_b": drug_b},
        tuple(items),
        len(hits),
        INTERACTION_LIMIT,
        notice=notice,
    )
