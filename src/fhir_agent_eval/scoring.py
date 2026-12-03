"""Text normalization and unit spellings shared by the oracle and the scorer.

Architecture.md section 4.4.8. The scoring functions themselves (SRS-025) are added with the
scorer; the oracle needs only these two definitions to write expected terms (SRS-021).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from typing import Final

SCORING_VERSION: Final = 1

# Accepted spellings per recorded UCUM unit code (NFKC already maps the superscript 2 to 2).
UNIT_SPELLINGS: Final[Mapping[str, tuple[str, ...]]] = {
    "kg": ("kg", "kilogram", "kilograms"),
    "kg/m2": ("kg/m2", "kg/m^2"),
    "cm": ("cm", "centimeter", "centimeters", "centimetre", "centimetres"),
    "%": ("%", "percent", "per cent"),
    "mg/dL": ("mg/dl",),
    "g/dL": ("g/dl",),
}

# Phrases by which an answer states that the curated table has no entry (section 4.4.8).
NO_ENTRY_PHRASES: Final[tuple[str, ...]] = (
    "no entry",
    "not listed",
    "not in the curated table",
    "not included in the curated table",
    "no listed interaction",
    "no interaction listed",
    "no interaction is listed",
)

_DASHES: Final[dict[int, str]] = {c: "-" for c in [*range(0x2010, 0x2016), 0x2212]}


def normalize_text(text: str) -> str:
    """NFKC, dash variants to '-', casefold, non-alphanumerics to one space, strip."""
    folded = unicodedata.normalize("NFKC", text).translate(_DASHES).casefold()
    chars = [c if c.isalnum() else " " for c in folded]
    return " ".join("".join(chars).split())
