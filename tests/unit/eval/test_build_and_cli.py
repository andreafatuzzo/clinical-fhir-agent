"""Unit tests of items, build, the split record, select_items and the build CLI
(SRS-021, SRS-022). Fixture cohort with invented content (conftest.py)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from fhir_agent_eval.__main__ import main
from fhir_agent_eval.build import build_datasets
from fhir_agent_eval.items import (
    Category,
    DatasetError,
    Expected,
    ExpectedValue,
    Item,
    dump_items,
    read_items,
)
from fhir_agent_eval.runner import SelectionError, TestSplitNotAllowed, select_items
from fhir_agent_eval.templates import TEMPLATES

ITEM_KEYS = [
    "item_id",
    "template",
    "template_version",
    "category",
    "split",
    "patient_ids",
    "question",
    "expected",
    "basis",
]


def written(cohort: Any, tmp_path: Path) -> Path:
    out = tmp_path / "datasets"
    assert main(["build", "--bundles-dir", str(cohort.root), "--out", str(out)]) == 0
    return out


def test_two_builds_give_identical_bytes(cohort: Any) -> None:
    first = build_datasets(cohort.root).files
    second = build_datasets(cohort.root).files
    assert first == second
    assert set(first) == {"dev.jsonl", "test.jsonl", "build.json"}


def test_items_carry_every_field_in_order_and_are_sorted(cohort: Any) -> None:
    out = build_datasets(cohort.root)
    assert out.items
    for name in ("dev.jsonl", "test.jsonl"):
        lines = out.files[name].decode("utf-8").splitlines()
        ids = [json.loads(line)["item_id"] for line in lines]
        assert ids == sorted(ids)
        for line in lines:
            obj = json.loads(line)
            assert list(obj) == ITEM_KEYS
            assert list(obj["expected"]) == [
                "behaviour",
                "scoring",
                "values",
                "distractors",
                "reference_groups",
            ]
            assert obj["item_id"].startswith(obj["template"] + "-")
            assert len(obj["item_id"]) == len(obj["template"]) + 9
            assert obj["split"] == name.removesuffix(".jsonl")
            assert obj["question"] and obj["patient_ids"]
    assert b"\r" not in out.files["dev.jsonl"] and out.files["dev.jsonl"].endswith(b"\n")


def test_no_patient_in_both_splits_and_split_is_recorded(cohort: Any) -> None:
    out = build_datasets(cohort.root)
    record = json.loads(out.files["build.json"])
    dev, test = set(record["split"]["dev"]), set(record["split"]["test"])
    assert dev.isdisjoint(test) and dev | test == {"p1-0000", "p2-0000", "p3-0000", "p4-0000"}
    for item in out.items:
        owners = dev if item.split == "dev" else test
        assert set(item.patient_ids) <= owners
    assert list(record) == [
        "dataset_version",
        "builder_version",
        "templates",
        "reference_date",
        "cohort_manifest_sha256",
        "interaction_table_sha256",
        "table_version",
        "split",
        "files",
    ]
    assert record["reference_date"] == "2026-12-01"
    assert set(record["templates"]) == {t.template_id for t in TEMPLATES}
    for name in ("dev.jsonl", "test.jsonl"):
        meta = record["files"][name]
        assert meta["items"] == sum(meta["by_template"].values())


def test_build_record_has_no_clock_or_machine_dependence(cohort: Any, tmp_path: Path) -> None:
    from shutil import copytree

    copy = tmp_path / "copy"
    copytree(cohort.root, copy)
    assert build_datasets(cohort.root).files == build_datasets(copy).files


def test_item_round_trip_and_invalid_files(tmp_path: Path) -> None:
    item = Item(
        "x-00000000",
        "x",
        1,
        Category.LOOKUP,
        "dev",
        ("p",),
        "Q é?",
        Expected(
            "answer",
            "values",
            (ExpectedValue("count", value=3, nouns=("visit",)),),
            (),
            (("Encounter/e",),),
        ),
        {"k": 1},
    )
    path = tmp_path / "d.jsonl"
    path.write_bytes(dump_items([item]))
    assert "é" in path.read_text("utf-8")  # not escaped
    assert read_items(path) == (item,)
    path.write_text('{"item_id": "x"}\n', encoding="utf-8")
    with pytest.raises(DatasetError):
        read_items(path)
    with pytest.raises(DatasetError):
        read_items(tmp_path / "missing.jsonl")


def test_select_items_refuses_test_before_reading_any_file(tmp_path: Path) -> None:
    empty = tmp_path / "no-datasets-here"  # does not exist: an attempt to read would fail otherwise
    with pytest.raises(TestSplitNotAllowed):
        select_items(empty, "test", allow_test=False)
    with pytest.raises(DatasetError):  # dev is read, and the missing file is reported
        select_items(empty, "dev", allow_test=False)


def test_select_items_selectors(cohort: Any, tmp_path: Path) -> None:
    out = written(cohort, tmp_path)
    everything = select_items(out, "dev", allow_test=False)
    assert [i.item_id for i in everything] == sorted(i.item_id for i in everything)
    assert all(i.split == "dev" for i in everything)
    template = everything[0].template
    one = select_items(out, "dev", allow_test=False, templates=[template], per_template=1)
    assert len(one) == 1 and one[0].template == template
    by_id = select_items(out, "dev", allow_test=False, item_ids=[everything[-1].item_id])
    assert by_id == (everything[-1],)
    assert all(i.split == "test" for i in select_items(out, "test", allow_test=True))
    with pytest.raises(SelectionError):
        select_items(out, "dev", allow_test=False, templates=["nope"])
    with pytest.raises(SelectionError):
        select_items(out, "dev", allow_test=False, item_ids=["nope-00000000"])


def test_cli_build_check_exit_codes(cohort: Any, tmp_path: Path) -> None:
    out = written(cohort, tmp_path)
    args: Sequence[str] = ["build", "--bundles-dir", str(cohort.root), "--out", str(out)]
    assert main([*args, "--check"]) == 0
    (out / "dev.jsonl").write_bytes((out / "dev.jsonl").read_bytes() + b"\n")
    assert main([*args, "--check"]) == 7
    (out / "build.json").unlink()
    assert main([*args, "--check"]) == 7
    assert main(["build", "--bundles-dir", str(tmp_path / "nothing"), "--out", str(out)]) == 3
    assert main([]) == 2
    assert main(["frobnicate"]) == 2


def test_cli_build_rejects_a_cohort_file_changed_after_the_manifest(
    cohort: Any, tmp_path: Path
) -> None:
    path = cohort.root / "patient-p2-0000.json"
    path.write_bytes(path.read_bytes() + b" ")
    assert main(["build", "--bundles-dir", str(cohort.root), "--out", str(tmp_path / "o")]) == 3
    assert not (tmp_path / "o").exists()


REPO = Path(__file__).parents[3]


def test_committed_datasets_equal_a_fresh_build() -> None:
    """What CI runs: the committed evals/datasets/ bytes equal an in-memory build."""
    expected = build_datasets(REPO / "data" / "bundles").files
    for name, data in expected.items():
        assert (REPO / "evals" / "datasets" / name).read_bytes() == data, name


def test_committed_datasets_have_disjoint_patients_and_every_category() -> None:
    dev = read_items(REPO / "evals" / "datasets" / "dev.jsonl")
    test = read_items(REPO / "evals" / "datasets" / "test.jsonl")
    assert {p for i in dev for p in i.patient_ids}.isdisjoint(
        {p for i in test for p in i.patient_ids}
    )
    for items in (dev, test):
        assert {i.category for i in items} == set(Category)
        assert len({i.item_id for i in items}) == len(items)
