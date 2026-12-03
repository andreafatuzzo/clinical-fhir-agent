"""Selection of dataset items for a run, and the guard of the ``test`` split (SRS-022).

Architecture.md section 4.4.5. The run machinery (SRS-024) is added to this module later.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from fhir_agent_eval.items import Item, read_items


class TestSplitNotAllowed(Exception):
    """The ``test`` split was requested without the explicit request (SRS-022)."""

    __test__ = False  # not a pytest test class


class SelectionError(ValueError):
    """An unknown template or item was named in the selection."""


def select_items(
    datasets_dir: Path,
    split: str,
    *,
    allow_test: bool,
    templates: Collection[str] | None = None,
    per_template: int | None = None,
    item_ids: Collection[str] | None = None,
) -> tuple[Item, ...]:
    """Items of one split, in ``item_id`` order, narrowed by the optional selectors.

    Raises ``TestSplitNotAllowed`` before opening any file when ``split`` is ``test`` and
    ``allow_test`` is false.
    """
    if split == "test" and not allow_test:
        raise TestSplitNotAllowed("the test split runs only on explicit request (--allow-test)")
    if split not in ("dev", "test"):
        raise SelectionError(f"unknown split {split!r}")
    items = sorted(read_items(datasets_dir / f"{split}.jsonl"), key=lambda i: i.item_id)
    if templates is not None:
        unknown = set(templates) - {i.template for i in items}
        if unknown:
            raise SelectionError(f"unknown template(s) in this split: {sorted(unknown)}")
        items = [i for i in items if i.template in templates]
    if item_ids is not None:
        unknown = set(item_ids) - {i.item_id for i in items}
        if unknown:
            raise SelectionError(f"unknown item(s) in this split: {sorted(unknown)}")
        items = [i for i in items if i.item_id in item_ids]
    if per_template is not None:
        taken: dict[str, int] = {}
        kept: list[Item] = []
        for item in items:
            taken[item.template] = taken.get(item.template, 0) + 1
            if taken[item.template] <= per_template:
                kept.append(item)
        items = kept
    return tuple(items)
