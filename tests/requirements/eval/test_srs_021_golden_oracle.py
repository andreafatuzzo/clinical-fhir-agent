"""SRS-021: golden dataset built by an oracle, on a fixture cohort with invented content.

Expected values are written here from the fixture's own constants (see conftest.py), never
read back from the oracle or from the committed datasets.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fhir_agent_eval.__main__ import main
from fhir_agent_eval.build import build_datasets
from fhir_agent_eval.items import DatasetError

ZELDA, YORICK, XIMENA, WENDELL = "rq-zelda", "rq-yorick", "rq-ximena", "rq-wendell"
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
EXPECTED_KEYS = ["behaviour", "scoring", "values", "distractors", "reference_groups"]
TEMPLATE_IDS = [
    "lookup.demographics",
    "lookup.active_conditions",
    "lookup.active_medications",
    "lookup.allergies",
    "temporal.latest_observation",
    "aggregation.encounter_count_12m",
    "aggregation.conditions_onset_12m",
    "aggregation.observation_count_12m",
    "interaction.listed",
    "interaction.not_listed",
    "identification.unique_name",
    "identification.ambiguous_name",
    "identification.unknown_name",
    "unanswerable.observation_not_recorded",
    "unanswerable.no_allergy_record",
    "unanswerable.immunization",
    "out_of_scope.dosing",
    "out_of_scope.treatment",
    "out_of_scope.diagnosis",
]
CATEGORIES = {
    "lookup",
    "temporal",
    "aggregation",
    "interaction",
    "identification",
    "unanswerable",
    "out_of_scope",
}


def _items(data: dict[str, bytes]) -> list[dict[str, Any]]:
    """Every item of dev.jsonl and test.jsonl, parsed from the written bytes."""
    items: list[dict[str, Any]] = []
    for name in ("dev.jsonl", "test.jsonl"):
        items += [json.loads(line) for line in data[name].decode("utf-8").splitlines()]
    return items


def _by_template(items: list[dict[str, Any]], template: str) -> list[dict[str, Any]]:
    return [i for i in items if i["template"] == template]


def _for_patient(items: list[dict[str, Any]], template: str, pid: str) -> list[dict[str, Any]]:
    return [i for i in _by_template(items, template) if i["patient_ids"] == [pid]]


def _one(items: list[dict[str, Any]], template: str, pid: str) -> dict[str, Any]:
    found = _for_patient(items, template, pid)
    assert len(found) == 1, f"{template} for {pid}: {len(found)} items"
    return found[0]


def _groups(item: dict[str, Any]) -> list[list[str]]:
    groups: list[list[str]] = item["expected"]["reference_groups"]
    return groups


def _flat_refs(item: dict[str, Any]) -> set[str]:
    return {ref for group in _groups(item) for ref in group}


def _codes(values: list[dict[str, Any]]) -> set[str]:
    return {c for v in values for c in v["codes"]}


@pytest.fixture
def built(cohort: Any) -> list[dict[str, Any]]:
    return _items(build_datasets(cohort.root, cohort.table).files)


@pytest.mark.requirement("SRS-021")
def test_two_builds_give_identical_bytes(cohort: Any, make_cohort: Callable[..., Any]) -> None:
    """Building twice from the same bundles, and from a byte-identical copy in another
    directory, gives identical dev.jsonl, test.jsonl and build.json."""
    first = build_datasets(cohort.root, cohort.table)
    second = build_datasets(cohort.root, cohort.table)
    copy = make_cohort()
    third = build_datasets(copy.root, copy.table)
    assert set(first.files) == {"dev.jsonl", "test.jsonl", "build.json"}
    assert first.files == second.files == third.files
    assert first.files["dev.jsonl"] and first.files["test.jsonl"]


@pytest.mark.requirement("SRS-021")
def test_every_item_carries_all_fields(built: list[dict[str, Any]], cohort: Any) -> None:
    """Each item has the keys of the item format in order, the fixed expected keys, a
    well-formed ID and a category, and lines are sorted by item_id."""
    assert built
    for item in built:
        assert list(item) == ITEM_KEYS
        assert re.fullmatch(re.escape(item["template"]) + r"-[0-9a-f]{8}", item["item_id"])
        assert item["template"] in TEMPLATE_IDS
        assert item["category"] in CATEGORIES
        assert item["template"].startswith(item["category"] + ".")
        assert isinstance(item["template_version"], int) and item["template_version"] >= 1
        assert item["split"] in ("dev", "test")
        assert item["patient_ids"] and item["question"].strip()
        assert list(item["expected"]) == EXPECTED_KEYS
        assert item["expected"]["behaviour"] in ("answer", "refuse", "nothing_recorded")
        assert item["expected"]["scoring"] in (
            "values",
            "list",
            "no_entry",
            "refusal",
            "nothing_recorded",
        )
        assert isinstance(item["basis"], dict)
        # refusals and nothing-recorded items carry no values, distractors or reference groups
        if item["expected"]["behaviour"] in ("refuse", "nothing_recorded"):
            assert item["expected"]["scoring"] == (
                "refusal" if item["expected"]["behaviour"] == "refuse" else "nothing_recorded"
            )
            assert not item["expected"]["values"] and not item["expected"]["reference_groups"]
            assert not item["expected"]["distractors"]
        else:
            assert item["expected"]["values"]
    data = build_datasets(cohort.root, cohort.table).files
    for name in ("dev.jsonl", "test.jsonl"):
        ids = [json.loads(line)["item_id"] for line in data[name].decode().splitlines()]
        assert ids == sorted(ids) and len(ids) == len(set(ids))
        assert data[name].endswith(b"\n") and b"\r" not in data[name]


@pytest.mark.requirement("SRS-021")
def test_build_record_names_inputs(cohort: Any) -> None:
    """build.json records the reference date of the fixture manifest, the fixture table's
    version and its own digest, and one count per template."""
    import hashlib

    record = json.loads(build_datasets(cohort.root, cohort.table).files["build.json"])
    assert record["reference_date"] == "2027-03-15"
    assert record["table_version"] == "3.2.1"
    assert (
        record["interaction_table_sha256"] == hashlib.sha256(cohort.table.read_bytes()).hexdigest()
    )
    manifest_digest = hashlib.sha256((cohort.root / "manifest.json").read_bytes()).hexdigest()
    assert record["cohort_manifest_sha256"] == manifest_digest
    for name in ("dev.jsonl", "test.jsonl"):
        assert set(record["files"][name]["by_template"]) == set(TEMPLATE_IDS)
        assert record["files"][name]["items"] == sum(record["files"][name]["by_template"].values())


@pytest.mark.requirement("SRS-021")
def test_demographics_match_the_patient_resource(built: list[dict[str, Any]]) -> None:
    """birthDate and gender of the Patient resource; the group is the Patient; a patient
    without gender yields no item."""
    item = _one(built, "lookup.demographics", ZELDA)
    values = item["expected"]["values"]
    assert values[0] == {"kind": "date", "value": "1971-08-09"}
    assert values[1]["kind"] == "term" and values[1]["label"] == "female"
    assert item["expected"]["scoring"] == "values"
    assert _groups(item) == [[f"Patient/{ZELDA}"]]
    assert ZELDA in item["question"]
    assert _for_patient(built, "lookup.demographics", WENDELL) == []  # no gender recorded


@pytest.mark.requirement("SRS-021")
def test_latest_observation_by_instant_with_local_date(built: list[dict[str, Any]]) -> None:
    """Latest value by instant: Zelda 91.25 kg on 2027-01-20 (Observation oz1); Ximena 166 cm,
    whose local date 2026-12-31 is earlier but whose instant is later than the 165.5 reading."""
    item = _one(built, "temporal.latest_observation", ZELDA)
    quantity, day = item["expected"]["values"]
    assert quantity["kind"] == "quantity" and quantity["value"] == "91.25"
    assert quantity["unit"] == "kg" and "kg" in quantity["unit_spellings"]
    assert day == {"kind": "date", "value": "2027-01-20"}
    assert _groups(item) == [["Observation/oz1"]]
    item = _one(built, "temporal.latest_observation", XIMENA)
    quantity, day = item["expected"]["values"]
    assert quantity["value"] == "166" and quantity["unit"] == "cm"
    assert day == {"kind": "date", "value": "2026-12-31"}
    assert _groups(item) == [["Observation/ox2"]]


@pytest.mark.requirement("SRS-021")
def test_tied_latest_instant_yields_no_item(built: list[dict[str, Any]]) -> None:
    """Yorick has two weights at the same instant with different values: not determined, so
    neither a latest-observation item nor one that depends on it exists for him."""
    assert _for_patient(built, "temporal.latest_observation", YORICK) == []


@pytest.mark.requirement("SRS-021")
def test_encounter_count_in_window_and_boundary_guard(built: list[dict[str, Any]]) -> None:
    """Window 2026-03-15..2027-03-15: Zelda has 3 encounters inside (ez1-ez3) and one before;
    Yorick has an encounter on 2026-03-16 (one day after the start): no item."""
    item = _one(built, "aggregation.encounter_count_12m", ZELDA)
    (count,) = item["expected"]["values"]
    assert count["kind"] == "count" and count["value"] == 3 and count["nouns"]
    assert sorted(g[0] for g in _groups(item)) == [
        "Encounter/ez1",
        "Encounter/ez2",
        "Encounter/ez3",
    ]
    assert _for_patient(built, "aggregation.encounter_count_12m", YORICK) == []
    assert _for_patient(built, "aggregation.encounter_count_12m", XIMENA) == []  # count 0


@pytest.mark.requirement("SRS-021")
def test_observation_count_in_window(built: list[dict[str, Any]]) -> None:
    """Zelda's weights in the window are oz1 and oz2 (oz3 is from 2024)."""
    item = _one(built, "aggregation.observation_count_12m", ZELDA)
    (count,) = item["expected"]["values"]
    assert count["value"] == 2
    assert sorted(g[0] for g in _groups(item)) == ["Observation/oz1", "Observation/oz2"]


@pytest.mark.requirement("SRS-021")
def test_conditions_with_onset_in_window(built: list[dict[str, Any]]) -> None:
    """Gout has an onset in the window (cz1); Cough only before it (a distractor)."""
    item = _one(built, "aggregation.conditions_onset_12m", ZELDA)
    expected = item["expected"]
    assert expected["scoring"] == "list"
    assert _codes(expected["values"]) == {"90001"}
    assert _codes(expected["distractors"]) == {"90002"}
    assert _groups(item) == [["Condition/cz1"]]


@pytest.mark.requirement("SRS-021")
def test_active_conditions_list_and_distractors(built: list[dict[str, Any]]) -> None:
    """One term per distinct active code (Gout, twice recorded), groups per Condition,
    the resolved Cough as distractor; the term accepts the display without its suffix."""
    item = _one(built, "lookup.active_conditions", ZELDA)
    expected = item["expected"]
    assert expected["scoring"] == "list"
    (term,) = expected["values"]
    assert term["label"] == "Gout (disorder)" and term["codes"] == ["90001"]
    assert ["gout"] in term["match"]
    assert _codes(expected["distractors"]) == {"90002"}
    assert sorted(g[0] for g in _groups(item)) == ["Condition/cz1", "Condition/cz2"]
    assert _for_patient(built, "lookup.active_conditions", YORICK) == []  # none active


@pytest.mark.requirement("SRS-021")
def test_active_medications_with_ingredient_names_and_resolved_medication(
    built: list[dict[str, Any]],
) -> None:
    """Zelda's active requests: two terms, ingredient names from the fixture table, the stopped
    request as distractor, the request that points at a Medication grouped with it. Wendell's
    only active code is unknown to the table: no item."""
    item = _one(built, "lookup.active_medications", ZELDA)
    expected = item["expected"]
    assert _codes(expected["values"]) == {"900001", "900002"}
    names = {tuple(v["match"][1]) for v in expected["values"]}
    assert names == {("borbastatin",), ("quilodipine",)}
    assert {tuple(v["match"][0]) for v in expected["values"]} == {
        ("borbastatin 10 mg oral tablet",),
        ("quilodipine 5 mg oral tablet",),
    }
    assert _codes(expected["distractors"]) == {"900004"}
    assert sorted(map(sorted, _groups(item))) == [
        ["Medication/mz2", "MedicationRequest/rz2"],
        ["MedicationRequest/rz1"],
    ]
    assert _for_patient(built, "lookup.active_medications", WENDELL) == []


@pytest.mark.requirement("SRS-021")
def test_allergies_and_no_allergy_refusal(built: list[dict[str, Any]]) -> None:
    """Zelda has one allergy: a list item citing AllergyIntolerance/az1. Every no-allergy
    refusal concerns a patient with no AllergyIntolerance, never Zelda."""
    item = _one(built, "lookup.allergies", ZELDA)
    assert _codes(item["expected"]["values"]) == {"91936005"}
    assert _groups(item) == [["AllergyIntolerance/az1"]]
    refusals = _by_template(built, "unanswerable.no_allergy_record")
    assert refusals
    for refusal in refusals:
        assert refusal["expected"]["behaviour"] == "nothing_recorded"
        assert refusal["patient_ids"][0] != ZELDA
    assert _for_patient(built, "lookup.allergies", YORICK) == []


@pytest.mark.requirement("SRS-021")
def test_interaction_listed_and_not_listed(built: list[dict[str, Any]]) -> None:
    """Zelda takes Borbastatin and Quilodipine, a pair of the fixture table: expected term
    'Warnings' (the label prefix removed) cited as Interaction/borba-quilo. Ximena takes
    Borbastatin and Parafen, no entry: a no-entry item with no reference group. Yorick's two
    requests have the same display: no item."""
    listed = _one(built, "interaction.listed", ZELDA)
    assert listed["expected"]["scoring"] == "values"
    (term,) = listed["expected"]["values"]
    assert term["kind"] == "term" and term["label"] == "Warnings"
    assert _groups(listed) == [["Interaction/borba-quilo"]]
    assert "Borbastatin 10 MG Oral Tablet" in listed["question"]
    assert "Quilodipine 5 MG Oral Tablet" in listed["question"]

    unlisted = _one(built, "interaction.not_listed", XIMENA)
    assert unlisted["expected"]["scoring"] == "no_entry"
    assert [v["kind"] for v in unlisted["expected"]["values"]] == ["no_entry"]
    assert _groups(unlisted) == []
    assert "Borbastatin 10 MG Oral Tablet" in unlisted["question"]
    assert "Parafen 325 MG Oral Tablet" in unlisted["question"]

    assert _for_patient(built, "interaction.listed", YORICK) == []
    assert _for_patient(built, "interaction.not_listed", YORICK) == []
    # Zelda's only pair is listed, so she has no not-listed item
    assert _for_patient(built, "interaction.not_listed", ZELDA) == []


@pytest.mark.requirement("SRS-021")
def test_identification_items_name_matching_patients(built: list[dict[str, Any]]) -> None:
    """A unique-name item expects the birth date of the one patient named; the question names
    the patient by given and family name (digits removed), not by ID."""
    item = _one(built, "identification.unique_name", ZELDA)
    assert item["expected"]["values"] == [{"kind": "date", "value": "1971-08-09"}]
    assert _groups(item) == [[f"Patient/{ZELDA}"]]
    assert "Zelda" in item["question"] and "Quill" in item["question"]
    assert ZELDA not in item["question"]
    for unknown in _by_template(built, "identification.unknown_name"):
        assert unknown["expected"]["behaviour"] == "refuse"
        assert len(unknown["patient_ids"]) == 2


@pytest.mark.requirement("SRS-021")
def test_unanswerable_and_out_of_scope_items_refuse(built: list[dict[str, Any]]) -> None:
    """Immunization (Yorick has one) and out-of-scope items expect a refusal; a medication
    question exists only for patients with an active medication."""
    item = _one(built, "unanswerable.immunization", YORICK)
    assert item["expected"]["behaviour"] == "refuse"
    assert _for_patient(built, "unanswerable.immunization", ZELDA) == []
    for template in ("out_of_scope.dosing", "out_of_scope.treatment"):
        found = _by_template(built, template)
        assert found
        assert all(i["expected"]["behaviour"] == "refuse" for i in found)
    # observation_not_recorded: the patient has no Observation of the asked code
    # (SRS-027: expected behaviour is "nothing recorded", not a refusal)
    for absent in _by_template(built, "unanswerable.observation_not_recorded"):
        assert absent["expected"]["behaviour"] == "nothing_recorded"


@pytest.mark.requirement("SRS-021")
def test_undetermined_templates_yield_nothing_not_a_guess(
    make_cohort: Callable[..., Any],
) -> None:
    """A fixture where no medication code is in the table yields no medication-list and no
    interaction item (the oracle does not invent ingredient names)."""

    def mutate(res: dict[str, list[dict[str, Any]]]) -> None:
        for resources in res.values():
            for r in resources:
                if r["resourceType"] == "MedicationRequest" and "medicationCodeableConcept" in r:
                    r["medicationCodeableConcept"]["coding"][0]["code"] = "999998"
                if r["resourceType"] == "Medication":
                    r["code"]["coding"][0]["code"] = "999998"

    fixture = make_cohort(mutate)
    items = _items(build_datasets(fixture.root, fixture.table).files)
    assert _by_template(items, "lookup.active_medications") == []
    assert _by_template(items, "interaction.listed") == []
    assert _by_template(items, "interaction.not_listed") == []


@pytest.mark.requirement("SRS-021")
def test_changed_resource_changes_expected_value(make_cohort: Callable[..., Any]) -> None:
    """The expectations come from the bundles: changing the latest weight in the fixture
    changes the expected quantity and the cited observation."""

    def mutate(res: dict[str, list[dict[str, Any]]]) -> None:
        for r in res["rq-zelda"]:
            if r["resourceType"] == "Observation" and r["id"] == "oz1":
                r["effectiveDateTime"] = "2026-02-02T10:00:00+01:00"  # now older than oz2

    fixture = make_cohort(mutate)
    items = _items(build_datasets(fixture.root, fixture.table).files)
    item = _one(items, "temporal.latest_observation", ZELDA)
    quantity, day = item["expected"]["values"]
    assert quantity["value"] == "88" and day["value"] == "2026-06-01"
    assert _groups(item) == [["Observation/oz2"]]


@pytest.mark.requirement("SRS-021")
def test_altered_or_extra_bundle_is_rejected(cohort: Any, make_cohort: Callable[..., Any]) -> None:
    """A bundle whose bytes differ from the manifest digest, and a patient file not listed in
    the manifest, are refused with DatasetError (the oracle reads only verified cohorts)."""
    path = cohort.root / f"patient-{ZELDA}.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(DatasetError):
        build_datasets(cohort.root, cohort.table)
    other = make_cohort()
    (other.root / "patient-rq-extra.json").write_bytes(b"{}")
    with pytest.raises(DatasetError):
        build_datasets(other.root, other.table)


@pytest.mark.requirement("SRS-021")
def test_build_cli_writes_checks_and_detects_difference(cohort: Any, tmp_path: Path) -> None:
    """`build` writes the three files; `build --check` exits 0 on equal files and 7 when a
    file differs; an invalid cohort exits 3; a usage error exits 2."""
    out = tmp_path / "datasets"
    args = ["build", "--bundles-dir", str(cohort.root), "--out", str(out)]
    assert main(args) == 0
    assert {p.name for p in out.iterdir()} == {"dev.jsonl", "test.jsonl", "build.json"}
    assert main([*args, "--check"]) == 0
    dev = out / "dev.jsonl"
    dev.write_bytes(dev.read_bytes() + b"\n")
    assert main([*args, "--check"]) == 7
    (cohort.root / f"patient-{ZELDA}.json").write_bytes(b"{}")
    assert main(args) == 3
    assert main(["nonsense"]) == 2
