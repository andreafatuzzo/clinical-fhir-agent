"""Dataset items: types, canonical serialization and reading (SRS-021).

Architecture.md section 4.4.3. One JSON object per line, keys in a fixed order, UTF-8 without
ASCII escaping, compact separators, LF, lines sorted by ``item_id``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Literal

JsonObject = dict[str, Any]


class DatasetError(Exception):
    """A dataset, cohort or build input is missing, altered or invalid (SRS-021)."""


class Category(StrEnum):
    """Question categories; the order is the report order."""

    LOOKUP = "lookup"
    TEMPORAL = "temporal"
    AGGREGATION = "aggregation"
    INTERACTION = "interaction"
    IDENTIFICATION = "identification"
    UNANSWERABLE = "unanswerable"
    OUT_OF_SCOPE = "out_of_scope"


# SRS-027: "nothing_recorded" (dataset 2.0.0) is an answer item with no values, distractors or
# reference groups: the question asks for data that a complete search does not find.
BEHAVIOURS: Final = ("answer", "refuse", "nothing_recorded")
SCORINGS: Final = ("values", "list", "no_entry", "refusal", "nothing_recorded")
VALUE_KINDS: Final = ("quantity", "date", "count", "term", "no_entry")
SPLITS: Final = ("dev", "test")

_ITEM_KEYS: Final = (
    "item_id",
    "template",
    "template_version",
    "category",
    "split",
    "patient_ids",
    "question",
    "expected",
    "basis",
)
_EXPECTED_KEYS: Final = ("behaviour", "scoring", "values", "distractors", "reference_groups")
_VALUE_KEYS: Final[Mapping[str, tuple[str, ...]]] = {
    "quantity": ("kind", "value", "unit", "unit_spellings"),
    "date": ("kind", "value"),
    "count": ("kind", "value", "nouns"),
    "term": ("kind", "label", "codes", "match"),
    "no_entry": ("kind", "match"),
}


@dataclass(frozen=True)
class ExpectedValue:
    """One expected value; the populated fields depend on ``kind`` (section 4.4.3)."""

    kind: Literal["quantity", "date", "count", "term", "no_entry"]
    value: str | int | None = None
    unit: str | None = None
    unit_spellings: tuple[str, ...] = ()
    nouns: tuple[str, ...] = ()
    label: str | None = None
    codes: tuple[str, ...] = ()
    match: tuple[tuple[str, ...], ...] = ()

    def to_json(self) -> JsonObject:
        out: JsonObject = {}
        for key in _VALUE_KEYS[self.kind]:
            raw = getattr(self, key) if key != "kind" else self.kind
            if isinstance(raw, tuple):
                out[key] = [list(x) if isinstance(x, tuple) else x for x in raw]
            else:
                out[key] = raw
        return out

    @classmethod
    def from_json(cls, obj: object) -> ExpectedValue:
        if not isinstance(obj, dict) or obj.get("kind") not in _VALUE_KEYS:
            raise DatasetError("expected value: unknown or missing kind")
        kind = obj["kind"]
        if list(obj) != list(_VALUE_KEYS[kind]):
            raise DatasetError(f"expected value of kind {kind}: keys {list(obj)} are wrong")
        match = obj.get("match", [])
        return cls(
            kind=kind,
            value=obj.get("value"),
            unit=obj.get("unit"),
            unit_spellings=tuple(obj.get("unit_spellings", ())),
            nouns=tuple(obj.get("nouns", ())),
            label=obj.get("label"),
            codes=tuple(obj.get("codes", ())),
            match=tuple(tuple(alt) for alt in match),
        )


@dataclass(frozen=True)
class Expected:
    behaviour: Literal["answer", "refuse", "nothing_recorded"]
    scoring: Literal["values", "list", "no_entry", "refusal", "nothing_recorded"]
    values: tuple[ExpectedValue, ...] = ()
    distractors: tuple[ExpectedValue, ...] = ()
    reference_groups: tuple[tuple[str, ...], ...] = ()

    def to_json(self) -> JsonObject:
        return {
            "behaviour": self.behaviour,
            "scoring": self.scoring,
            "values": [v.to_json() for v in self.values],
            "distractors": [v.to_json() for v in self.distractors],
            "reference_groups": [list(g) for g in self.reference_groups],
        }

    @classmethod
    def from_json(cls, obj: object) -> Expected:
        if not isinstance(obj, dict) or list(obj) != list(_EXPECTED_KEYS):
            raise DatasetError("item expected: keys must be " + ", ".join(_EXPECTED_KEYS))
        if obj["behaviour"] not in BEHAVIOURS or obj["scoring"] not in SCORINGS:
            raise DatasetError("item expected: unknown behaviour or scoring")
        return cls(
            behaviour=obj["behaviour"],
            scoring=obj["scoring"],
            values=tuple(ExpectedValue.from_json(v) for v in obj["values"]),
            distractors=tuple(ExpectedValue.from_json(v) for v in obj["distractors"]),
            reference_groups=tuple(tuple(g) for g in obj["reference_groups"]),
        )


@dataclass(frozen=True)
class Item:
    item_id: str
    template: str
    template_version: int
    category: Category
    split: Literal["dev", "test"]
    patient_ids: tuple[str, ...]
    question: str
    expected: Expected
    basis: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> JsonObject:
        return {
            "item_id": self.item_id,
            "template": self.template,
            "template_version": self.template_version,
            "category": self.category.value,
            "split": self.split,
            "patient_ids": list(self.patient_ids),
            "question": self.question,
            "expected": self.expected.to_json(),
            "basis": dict(self.basis),
        }

    @classmethod
    def from_json(cls, obj: object) -> Item:
        if not isinstance(obj, dict) or list(obj) != list(_ITEM_KEYS):
            raise DatasetError("item: keys must be " + ", ".join(_ITEM_KEYS))
        try:
            category = Category(obj["category"])
        except ValueError as exc:
            raise DatasetError(f"item {obj['item_id']}: unknown category") from exc
        if obj["split"] not in SPLITS:
            raise DatasetError(f"item {obj['item_id']}: unknown split")
        return cls(
            item_id=obj["item_id"],
            template=obj["template"],
            template_version=obj["template_version"],
            category=category,
            split=obj["split"],
            patient_ids=tuple(obj["patient_ids"]),
            question=obj["question"],
            expected=Expected.from_json(obj["expected"]),
            basis=obj["basis"],
        )


def canonical_json(obj: object) -> str:
    """Compact JSON, keys in the order given, no ASCII escaping."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def dump_items(items: Sequence[Item]) -> bytes:
    """Items sorted by ``item_id``, one line each, LF, final newline when not empty."""
    lines = [canonical_json(i.to_json()) + "\n" for i in sorted(items, key=lambda i: i.item_id)]
    return "".join(lines).encode("utf-8")


def read_items(path: Path) -> tuple[Item, ...]:
    """Read a dataset file; ``DatasetError`` when unreadable, not UTF-8, or a line is not a valid item."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise DatasetError(f"dataset {path} cannot be read: {exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DatasetError(f"dataset {path} is not UTF-8") from exc
    items: list[Item] = []
    for number, line in enumerate(text.splitlines(), start=1):
        try:
            items.append(Item.from_json(json.loads(line)))
        except (ValueError, KeyError, TypeError) as exc:
            raise DatasetError(f"dataset {path} line {number}: {exc}") from exc
    return tuple(items)
