"""SRS-022: split by patient, deterministic, and the guard of the ``test`` split.

The clause "a test run adds an entry to the history" depends on the run ledger (SRS-024
machinery) and is verified by a later test, once the ledger exists.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fhir_agent_eval.build import build_datasets
from fhir_agent_eval.items import DatasetError, read_items
from fhir_agent_eval.runner import SelectionError, TestSplitNotAllowed, select_items
from fhir_agent_eval.split import assign_splits

ALL = {"rq-zelda", "rq-yorick", "rq-ximena", "rq-wendell"}


def _build_json(data: dict[str, bytes]) -> dict[str, Any]:
    record: dict[str, Any] = json.loads(data["build.json"])
    return record


def _write(directory: Path, data: dict[str, bytes]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in data.items():
        (directory / name).write_bytes(content)
    return directory


@pytest.mark.requirement("SRS-022")
def test_splits_share_no_patient(cohort: Any) -> None:
    """The recorded dev and test patient lists are disjoint and together cover the cohort;
    every item's patients all belong to the list of the item's own split."""
    data = build_datasets(cohort.root, cohort.table).files
    split = _build_json(data)["split"]
    dev, test = set(split["dev"]), set(split["test"])
    assert dev and test and not dev & test
    assert dev | test == ALL
    for name, owners in (("dev.jsonl", dev), ("test.jsonl", test)):
        for line in data[name].decode("utf-8").splitlines():
            item = json.loads(line)
            assert item["split"] == name.removesuffix(".jsonl")
            assert set(item["patient_ids"]) <= owners
    dev_patients = {
        p
        for line in data["dev.jsonl"].decode().splitlines()
        for p in json.loads(line)["patient_ids"]
    }
    test_patients = {
        p
        for line in data["test.jsonl"].decode().splitlines()
        for p in json.loads(line)["patient_ids"]
    }
    assert not dev_patients & test_patients


@pytest.mark.requirement("SRS-022")
def test_assignment_is_identical_across_builds_and_recorded(
    cohort: Any, make_cohort: Callable[..., Any]
) -> None:
    """Two builds, and a build of a copy of the cohort in another directory, record the same
    assignment; the method and the salt are in build.json."""
    first = _build_json(build_datasets(cohort.root, cohort.table).files)["split"]
    again = _build_json(build_datasets(cohort.root, cohort.table).files)["split"]
    copy = make_cohort()
    other = _build_json(build_datasets(copy.root, copy.table).files)["split"]
    assert first == again == other
    assert first["method"] and first["salt"] == "clinical-fhir-agent/eval-split/v1"
    assert first["dev"] == sorted(first["dev"]) and first["test"] == sorted(first["test"])


@pytest.mark.requirement("SRS-022")
def test_assign_splits_is_deterministic_balanced_and_stratified() -> None:
    """On ten invented IDs with four of stratum 1: independent of input order, two splits only,
    sizes differ by at most one, the stratum-1 patients divided evenly."""
    ids = [f"pt-{n:02d}" for n in range(10)]
    stratum = {pid: int(n in (1, 4, 6, 9)) for n, pid in enumerate(ids)}
    first = dict(assign_splits(ids, lambda pid: stratum[pid]))
    shuffled = ids[:]
    random.Random(7).shuffle(shuffled)
    second = dict(assign_splits(shuffled, lambda pid: stratum[pid]))
    assert first == second
    assert set(first) == set(ids) and set(first.values()) == {"dev", "test"}
    sizes = [sum(1 for s in first.values() if s == name) for name in ("dev", "test")]
    assert abs(sizes[0] - sizes[1]) <= 1
    flagged = [first[pid] for pid in ids if stratum[pid]]
    assert flagged.count("dev") == flagged.count("test") == 2


@pytest.mark.requirement("SRS-022")
def test_item_with_patients_in_both_splits_is_dropped(cohort: Any) -> None:
    """Identification items with two patients exist only when both are in one split."""
    data = build_datasets(cohort.root, cohort.table).files
    split = _build_json(data)["split"]
    owner = {pid: name for name in ("dev", "test") for pid in split[name]}
    for name in ("dev.jsonl", "test.jsonl"):
        for line in data[name].decode().splitlines():
            item = json.loads(line)
            assert {owner[p] for p in item["patient_ids"]} == {item["split"]}


@pytest.mark.requirement("SRS-022")
def test_test_split_is_refused_without_explicit_request_before_any_file_is_read(
    tmp_path: Path,
) -> None:
    """The directory has no test.jsonl (and no dev.jsonl): requesting test without
    allow_test raises TestSplitNotAllowed, not a missing-file error, so no file was opened;
    with allow_test the missing file is reported."""
    empty = tmp_path / "no-datasets"
    empty.mkdir()
    with pytest.raises(TestSplitNotAllowed):
        select_items(empty, "test", allow_test=False)
    with pytest.raises(TestSplitNotAllowed):
        select_items(tmp_path / "does-not-exist", "test", allow_test=False)
    with pytest.raises(DatasetError):
        select_items(empty, "test", allow_test=True)


@pytest.mark.requirement("SRS-022")
def test_select_items_reads_the_requested_split_only(cohort: Any, tmp_path: Path) -> None:
    """dev needs no flag and returns exactly the dev items; test with allow_test returns
    exactly the test items; selectors narrow the result and unknown ones are errors."""
    output = build_datasets(cohort.root, cohort.table)
    directory = _write(tmp_path / "datasets", dict(output.files))
    dev = select_items(directory, "dev", allow_test=False)
    test = select_items(directory, "test", allow_test=True)
    assert {i.item_id for i in dev} == {i.item_id for i in output.items if i.split == "dev"}
    assert {i.item_id for i in test} == {i.item_id for i in output.items if i.split == "test"}
    assert dev == read_items(directory / "dev.jsonl")
    assert all(i.split == "dev" for i in dev) and all(i.split == "test" for i in test)
    # allow_test does not leak the test items into a dev selection
    assert not {i.item_id for i in dev} & {i.item_id for i in test}
    template = dev[0].template
    narrowed = select_items(directory, "dev", allow_test=False, templates={template})
    assert narrowed and {i.template for i in narrowed} == {template}
    one = select_items(directory, "dev", allow_test=False, item_ids={dev[0].item_id})
    assert [i.item_id for i in one] == [dev[0].item_id]
    with pytest.raises(SelectionError):
        select_items(directory, "dev", allow_test=False, templates={"no.such_template"})
    with pytest.raises(SelectionError):
        select_items(directory, "dev", allow_test=False, item_ids={"no.such-00000000"})
    # an item of the test split is not selectable from dev
    with pytest.raises(SelectionError):
        select_items(directory, "dev", allow_test=False, item_ids={test[0].item_id})
