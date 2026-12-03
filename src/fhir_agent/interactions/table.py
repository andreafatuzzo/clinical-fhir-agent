"""Curated interaction table: loading, integrity check and matching (SRS-016).

Architecture.md section 4.3.11. The committed table is shipped as package data and its
SHA-256 is the constant ``TABLE_SHA256``, changed in the same reviewed change as the file.
The format was revised for the openFDA build (OP-015, scripts/build_interaction_table.py,
SRS-020): sources carry the label identity, ingredients carry RxNorm codes, and severity
is one of ``SEVERITY_VALUES``. Until the table is built and reviewed the committed table is
version 0.0.0 and empty, so every lookup returns the no-entry statement (HAZ-009).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Final

TABLE_SHA256: Final = "63e7ac2912b387e17b5550b180fce954a2b0760090e5c549cf0b00524c55642c"

_SEMVER: Final = re.compile(r"^\d+\.\d+\.\d+$")
_ID: Final = re.compile(r"^[a-z0-9-]{1,40}$")
_DATE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TOP_KEYS: Final = frozenset({"table_version", "sources", "ingredients", "entries"})
_SET_ID: Final = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DIGITS: Final = re.compile(r"^\d+$")
_EFFECTIVE: Final = re.compile(r"^\d{8}$")
_SOURCE_KEYS: Final = frozenset(
    {"citation", "url", "licence", "accessed", "set_id", "spl_version", "effective_time"}
)
_INGREDIENT_KEYS: Final = frozenset({"rxnorm_codes", "synonyms"})
# Where the label places the statement (labels have no severity scale; option A, ADR 0007).
SEVERITY_VALUES: Final[frozenset[str]] = frozenset(
    {
        "label section: Boxed Warning",
        "label section: Contraindications",
        "OTC label: Do not use",
        "label section: Warnings and Precautions",
        "label section: Warnings",
        "label section: Precautions",
        "OTC label: Ask a doctor before use",
        "OTC label: Ask a doctor or pharmacist before use",
        "OTC label: Stop use and ask a doctor",
        "label section: Drug Interactions",
    }
)
_ENTRY_KEYS: Final = frozenset(
    {"id", "drug_a", "drug_b", "interaction", "severity", "source", "source_location", "added_in"}
)
_DRUG_KEYS: Final = frozenset({"label", "ingredients"})


class InteractionTableError(Exception):
    """The table file is missing, altered or invalid (SRS-016)."""


@dataclass(frozen=True)
class TableSource:
    citation: str
    url: str
    licence: str
    accessed: str
    set_id: str
    spl_version: str
    effective_time: str


@dataclass(frozen=True)
class IngredientInfo:
    name: str
    rxnorm_codes: tuple[str, ...]
    synonyms: tuple[str, ...]


@dataclass(frozen=True)
class DrugSide:
    label: str
    ingredients: frozenset[str]


@dataclass(frozen=True)
class InteractionEntry:
    id: str
    drug_a: DrugSide
    drug_b: DrugSide
    interaction: str
    severity: str
    source: str
    source_location: str
    added_in: str


@dataclass(frozen=True)
class InteractionTable:
    table_version: str
    sources: Mapping[str, TableSource]
    ingredients: Mapping[str, IngredientInfo]
    entries: tuple[InteractionEntry, ...]


def normalize_drug_text(text: str) -> str:
    """NFKC, casefold, each run of non-alphanumerics becomes one space, strip."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[^0-9a-zÀ-￿]+", " ", folded).strip()


def _fail(message: str) -> InteractionTableError:
    return InteractionTableError(f"invalid interaction table: {message}")


def _nonempty(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(f"{what} must be a non-empty string")
    return value


def _object(value: object, keys: frozenset[str], what: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise _fail(f"{what} must be an object with exactly the keys {sorted(keys)}")
    return value


def _semver(value: object, what: str) -> str:
    if not isinstance(value, str) or not _SEMVER.fullmatch(value):
        raise _fail(f"{what} must be MAJOR.MINOR.PATCH")
    return value


def parse_table(data: object) -> InteractionTable:
    """Validate the decoded JSON and build the table (every rule of section 4.3.11)."""
    root = _object(data, _TOP_KEYS, "table")
    version = _semver(root["table_version"], "table_version")
    if not isinstance(root["sources"], dict):
        raise _fail("sources must be an object")
    sources: dict[str, TableSource] = {}
    for key, raw in root["sources"].items():
        obj = _object(raw, _SOURCE_KEYS, f"source {key!r}")
        accessed = _nonempty(obj["accessed"], f"source {key!r} accessed")
        if not _DATE.fullmatch(accessed):
            raise _fail(f"source {key!r} accessed must be YYYY-MM-DD")
        pattern_fields = (
            ("set_id", _SET_ID),
            ("spl_version", _DIGITS),
            ("effective_time", _EFFECTIVE),
        )
        for field, pattern in pattern_fields:
            value = obj[field]
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise _fail(f"source {key!r} {field} is not valid")
        sources[key] = TableSource(
            _nonempty(obj["citation"], f"source {key!r} citation"),
            _nonempty(obj["url"], f"source {key!r} url"),
            _nonempty(obj["licence"], f"source {key!r} licence"),
            accessed,
            obj["set_id"],
            obj["spl_version"],
            obj["effective_time"],
        )
    if not isinstance(root["ingredients"], dict):
        raise _fail("ingredients must be an object")
    ingredients: dict[str, IngredientInfo] = {}
    seen_names: set[str] = set()
    for name, raw in root["ingredients"].items():
        obj = _object(raw, _INGREDIENT_KEYS, f"ingredient {name!r}")
        synonyms = obj["synonyms"]
        if not isinstance(synonyms, list) or not all(isinstance(x, str) for x in synonyms):
            raise _fail(f"ingredient {name!r} synonyms must be a list of strings")
        codes = obj["rxnorm_codes"]
        if (
            not isinstance(codes, list)
            or not codes
            or not all(isinstance(c, str) and _DIGITS.fullmatch(c) for c in codes)
            or len(set(codes)) != len(codes)
        ):
            raise _fail(
                f"ingredient {name!r} rxnorm_codes must be a non-empty list of unique codes"
            )
        for text in (name, *synonyms):
            if not text or normalize_drug_text(text) != text:
                raise _fail(f"ingredient name {text!r} must be lower case and normalized")
            if text in seen_names:
                raise _fail(f"ingredient name or synonym {text!r} is not unique")
            seen_names.add(text)
        ingredients[name] = IngredientInfo(name, tuple(codes), tuple(synonyms))
    if not isinstance(root["entries"], list):
        raise _fail("entries must be a list")
    entries: list[InteractionEntry] = []
    ids: set[str] = set()
    for raw in root["entries"]:
        obj = _object(raw, _ENTRY_KEYS, "entry")
        entry_id = obj["id"]
        if not isinstance(entry_id, str) or not _ID.fullmatch(entry_id):
            raise _fail(f"entry id {entry_id!r} must match ^[a-z0-9-]{{1,40}}$")
        if entry_id in ids:
            raise _fail(f"entry id {entry_id!r} is not unique")
        ids.add(entry_id)
        sides: list[DrugSide] = []
        for side in ("drug_a", "drug_b"):
            drug = _object(obj[side], _DRUG_KEYS, f"entry {entry_id!r} {side}")
            members = drug["ingredients"]
            if (
                not isinstance(members, list)
                or not members
                or not all(isinstance(x, str) for x in members)
            ):
                raise _fail(f"entry {entry_id!r} {side} ingredients must be a non-empty list")
            for member in members:
                if member not in ingredients:
                    raise _fail(f"entry {entry_id!r} names unknown ingredient {member!r}")
            sides.append(
                DrugSide(_nonempty(drug["label"], f"entry {entry_id!r} label"), frozenset(members))
            )
        source = obj["source"]
        if not isinstance(source, str) or source not in sources:
            raise _fail(f"entry {entry_id!r} names unknown source {source!r}")
        severity = _nonempty(obj["severity"], f"entry {entry_id!r} severity")
        if severity not in SEVERITY_VALUES:
            raise _fail(f"entry {entry_id!r} severity {severity!r} is not an allowed value")
        entries.append(
            InteractionEntry(
                entry_id,
                sides[0],
                sides[1],
                _nonempty(obj["interaction"], f"entry {entry_id!r} interaction"),
                severity,
                source,
                _nonempty(obj["source_location"], f"entry {entry_id!r} source_location"),
                _semver(obj["added_in"], f"entry {entry_id!r} added_in"),
            )
        )
    return InteractionTable(version, sources, ingredients, tuple(entries))


def load_table(path: Path | None = None, expected_sha256: str = TABLE_SHA256) -> InteractionTable:
    """Digest of the file bytes first, then validation (SRS-016)."""
    label = "table.json" if path is None else str(path)
    try:
        raw = (
            resources.files("fhir_agent.interactions").joinpath("table.json").read_bytes()
            if path is None
            else path.read_bytes()
        )
    except OSError as exc:
        raise InteractionTableError(f"cannot read interaction table {label}") from exc
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        raise InteractionTableError(
            f"interaction table {label} has SHA-256 {actual}, expected {expected_sha256}"
        )
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _fail(f"{label} is not valid UTF-8 JSON") from exc
    return parse_table(data)


def ingredients_of(table: InteractionTable, text: str) -> frozenset[str]:
    """Ingredients of the table named in ``text`` (RxNorm code, name, synonym or display)."""
    normalized = normalize_drug_text(text)
    if not normalized:
        return frozenset()
    if normalized.isdigit():
        return frozenset(
            n for n, info in table.ingredients.items() if normalized in info.rxnorm_codes
        )
    names = sorted(
        ((alias, n) for n, i in table.ingredients.items() for alias in (n, *i.synonyms)),
        key=lambda pair: (-len(pair[0]), pair[0]),
    )
    work = f" {normalized} "
    found: set[str] = set()
    for alias, ingredient in names:
        needle = f" {alias} "
        start = work.find(needle)
        while start != -1:
            found.add(ingredient)
            begin, end = start + 1, start + 1 + len(alias)
            work = work[:begin] + "#" * len(alias) + work[end:]
            start = work.find(needle)
    return frozenset(found)


def lookup(table: InteractionTable, drug_a: str, drug_b: str) -> tuple[InteractionEntry, ...]:
    """Entries matching the two inputs at ingredient level, in either order, sorted by id."""
    a = ingredients_of(table, drug_a)
    b = ingredients_of(table, drug_b)
    hits = [
        e
        for e in table.entries
        if (a & e.drug_a.ingredients and b & e.drug_b.ingredients)
        or (a & e.drug_b.ingredients and b & e.drug_a.ingredients)
    ]
    return tuple(sorted(hits, key=lambda e: e.id))
