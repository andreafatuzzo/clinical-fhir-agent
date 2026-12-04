"""Build the evaluation datasets from the cohort bundles and the interaction table.

SRS-021 (items computed by the oracle, offline, deterministic) and SRS-022 (split by patient
recorded in ``build.json``). Architecture.md sections 4.4.3 to 4.4.5.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from fhir_agent import __version__
from fhir_agent.fhir.manifest import sha256_bytes
from fhir_agent.interactions.table import (
    TABLE_SHA256,
    InteractionTable,
    InteractionTableError,
    load_table,
)
from fhir_agent_eval.cohort import load_cohort_view
from fhir_agent_eval.items import DatasetError, Item, canonical_json, dump_items
from fhir_agent_eval.split import SPLIT_METHOD, SPLIT_SALT, assign_splits
from fhir_agent_eval.templates import (
    TEMPLATES,
    Candidate,
    OracleContext,
    Template,
    has_listed_pair,
    sha_hex,
)

DATASET_VERSION: Final = "2.0.0"
FILE_NAMES: Final = ("dev.jsonl", "test.jsonl", "build.json")


@dataclass(frozen=True)
class BuildOutput:
    """The three files ``build`` writes (name to bytes) and the items they hold."""

    files: Mapping[str, bytes]
    items: tuple[Item, ...]


def item_id(template: Template, candidate: Candidate) -> str:
    """Template ID, ``-``, first 8 hex digits of SHA-256 of the item's defining inputs."""
    text = "|".join(
        (
            template.template_id,
            str(template.version),
            ",".join(sorted(candidate.patient_ids)),
            json.dumps(
                dict(candidate.params), sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ),
        )
    )
    return f"{template.template_id}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]}"


def _load_table(table_path: Path | None) -> tuple[InteractionTable, str]:
    try:
        if table_path is None:
            return load_table(), TABLE_SHA256
        digest = sha256_bytes(table_path.read_bytes())
        return load_table(table_path, digest), digest
    except (InteractionTableError, OSError) as exc:
        raise DatasetError(str(exc)) from exc


def build_datasets(
    bundles_dir: Path,
    table_path: Path | None = None,
    *,
    templates: Sequence[Template] = TEMPLATES,
) -> BuildOutput:
    """Pure apart from reading files: the same inputs always give the same bytes."""
    cohort = load_cohort_view(bundles_dir)
    table, table_digest = _load_table(table_path)
    splits = dict(
        assign_splits(
            cohort.patients, lambda pid: int(has_listed_pair(table, cohort.patients[pid]))
        )
    )
    ctx = OracleContext(cohort, table, splits)
    chosen: list[Item] = []
    for template in templates:
        by_split: dict[str, dict[str, Item]] = {"dev": {}, "test": {}}
        for cand in template.candidates(ctx):
            owners = {splits[p] for p in cand.patient_ids}
            if len(owners) != 1:
                continue  # an item whose patients fall in both splits is dropped
            split = owners.pop()
            iid = item_id(template, cand)
            by_split[split][iid] = Item(
                item_id=iid,
                template=template.template_id,
                template_version=template.version,
                category=template.category,
                split="dev" if split == "dev" else "test",
                patient_ids=tuple(sorted(cand.patient_ids)),
                question=cand.question,
                expected=cand.expected,
                basis=dict(cand.basis),
            )
        for items in by_split.values():
            ranked = sorted(items.values(), key=lambda i: sha_hex(f"{i.template}|{i.item_id}"))
            chosen.extend(ranked[: template.per_split])
    dev = [i for i in chosen if i.split == "dev"]
    test = [i for i in chosen if i.split == "test"]
    dev_bytes, test_bytes = dump_items(dev), dump_items(test)
    record = {
        "dataset_version": DATASET_VERSION,
        "builder_version": __version__,
        "templates": {t.template_id: t.version for t in templates},
        "reference_date": cohort.reference_date.isoformat(),
        "cohort_manifest_sha256": cohort.manifest_sha256,
        "interaction_table_sha256": table_digest,
        "table_version": table.table_version,
        "split": {
            "method": SPLIT_METHOD,
            "salt": SPLIT_SALT,
            "dev": sorted(p for p, s in splits.items() if s == "dev"),
            "test": sorted(p for p, s in splits.items() if s == "test"),
        },
        "files": {
            "dev.jsonl": _file_record(dev_bytes, dev, templates),
            "test.jsonl": _file_record(test_bytes, test, templates),
        },
    }
    build_json = (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return BuildOutput(
        {"dev.jsonl": dev_bytes, "test.jsonl": test_bytes, "build.json": build_json},
        tuple(sorted(chosen, key=lambda i: (i.split, i.item_id))),
    )


def _file_record(
    data: bytes, items: Sequence[Item], templates: Sequence[Template]
) -> dict[str, object]:
    return {
        "sha256": sha256_bytes(data),
        "items": len(items),
        "by_template": {
            t.template_id: sum(1 for i in items if i.template == t.template_id) for t in templates
        },
    }


__all__ = [
    "DATASET_VERSION",
    "FILE_NAMES",
    "BuildOutput",
    "build_datasets",
    "canonical_json",
    "item_id",
]
