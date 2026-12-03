"""Unit tests of the cohort view, dates, text helpers and the split (SRS-021, SRS-022)."""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from fhir_agent_eval.cohort import (
    in_window,
    instant,
    load_cohort_view,
    local_date,
    window_12m,
    window_is_clear,
)
from fhir_agent_eval.items import DatasetError
from fhir_agent_eval.scoring import normalize_text
from fhir_agent_eval.split import SPLIT_SALT, assign_splits
from fhir_agent_eval.templates import term_phrases

D = datetime.date


def test_local_date_is_the_written_date_not_utc() -> None:
    assert local_date("2025-12-31T23:00:00-05:00") == D(2025, 12, 31)
    assert local_date("2026-01-01T00:30:00+02:00") == D(2026, 1, 1)
    with pytest.raises(DatasetError):
        local_date("not a date")


def test_instant_orders_by_the_full_instant_and_takes_naive_as_utc() -> None:
    assert instant("2026-01-01T00:30:00+02:00") < instant("2025-12-31T23:00:00-05:00")
    assert instant("2026-01-01T00:00:00") == instant("2026-01-01T00:00:00Z")
    assert instant("2026-01-01") == instant("2026-01-01T00:00:00Z")


def test_window_start_is_one_year_earlier_and_29_february_goes_to_28() -> None:
    assert window_12m(D(2026, 12, 1)) == (D(2025, 12, 1), D(2026, 12, 1))
    assert window_12m(D(2028, 2, 29)) == (D(2027, 2, 28), D(2028, 2, 29))
    assert in_window(D(2025, 12, 1), D(2026, 12, 1))
    assert not in_window(D(2025, 11, 30), D(2026, 12, 1))
    assert in_window(D(2026, 12, 1), D(2026, 12, 1))


def test_boundary_guard_rejects_dates_near_the_start_or_on_the_reference() -> None:
    ref = D(2026, 12, 1)
    assert window_is_clear([D(2025, 11, 29), D(2026, 3, 3)], ref)
    for near in (D(2025, 11, 30), D(2025, 12, 1), D(2025, 12, 2), D(2026, 12, 1), D(2027, 1, 1)):
        assert not window_is_clear([D(2026, 3, 3), near], ref)


def test_normalize_text_folds_case_dashes_and_punctuation() -> None:
    assert normalize_text("  Type-2" + chr(0x2013) + "Diabetes (X)  ") == "type 2 diabetes x"
    assert normalize_text("kg/m" + chr(0xB2)) == "kg m2"
    assert normalize_text("") == ""


def test_term_phrases_strip_trailing_parentheses_repeatedly() -> None:
    assert term_phrases("Eggs (edible) (substance)") == "eggs"
    assert term_phrases("Anemia (disorder)") == "anemia"
    assert term_phrases("Heart (left) failure") == "heart left failure"
    assert term_phrases("(disorder)") == ""


def test_load_cohort_view_groups_by_patient_and_keeps_decimals(cohort: Any) -> None:
    root = cohort.root
    view = load_cohort_view(root)
    assert view.reference_date == D(2026, 12, 1)
    assert sorted(view.patients) == ["p1-0000", "p2-0000", "p3-0000", "p4-0000"]
    weight = view.patients["p1-0000"].of_type("Observation")[0]
    assert weight["valueQuantity"]["value"] == Decimal("70.50")
    assert str(weight["valueQuantity"]["value"]) == "70.50"
    assert "m2" in view.patients["p1-0000"].medications


def test_load_cohort_view_rejects_a_changed_file(
    cohort: Any,
) -> None:
    root = cohort.root
    path = root / "patient-p4-0000.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(DatasetError, match="digest"):
        load_cohort_view(root)


def test_load_cohort_view_rejects_a_missing_and_an_extra_file(
    cohort: Any,
) -> None:
    root = cohort.root
    (root / "extra.json").write_text("{}")
    with pytest.raises(DatasetError, match="not listed"):
        load_cohort_view(root)
    (root / "extra.json").unlink()
    (root / "patient-p4-0000.json").unlink()
    with pytest.raises(DatasetError, match="cannot be read"):
        load_cohort_view(root)


def test_load_cohort_view_rejects_a_missing_manifest(tmp_path: Path) -> None:
    with pytest.raises(DatasetError):
        load_cohort_view(tmp_path)


def test_split_alternates_within_strata_and_is_stable() -> None:
    ids = [f"patient-{n:02d}" for n in range(50)]
    stratum: Callable[[str], int] = lambda p: 1 if int(p[-2:]) < 11 else 0  # noqa: E731
    first = assign_splits(ids, stratum)
    assert first == assign_splits(reversed(ids), stratum)
    assert sorted(first) == sorted(ids)
    assert sum(1 for s in first.values() if s == "dev") == 25
    rare = [p for p in ids if stratum(p)]
    assert (
        abs(sum(1 for p in rare if first[p] == "dev") - sum(1 for p in rare if first[p] == "test"))
        <= 1
    )
    assert "eval-split" in SPLIT_SALT


def test_split_changes_with_the_patient_set_only_by_assignment_rule() -> None:
    result = assign_splits(["b", "a", "c"], lambda _: 0)
    assert sorted(result.values()) == ["dev", "dev", "test"]
    assert set(result) == {"a", "b", "c"}
    assert json.dumps(sorted(result.items()))  # serializable
