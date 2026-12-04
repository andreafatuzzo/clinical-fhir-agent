"""Unit tests of the templates on the fixture cohort (SRS-021).

Each expected value is checked against the fixture resources written in conftest.py, and the
cases where the answer is not determined must yield no item.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fhir_agent.interactions.table import load_table
from fhir_agent_eval.cohort import load_cohort_view
from fhir_agent_eval.templates import (
    TEMPLATES,
    Candidate,
    OracleContext,
    name_matches,
    official_words,
)

P1, P2, P3, P4 = "p1-0000", "p2-0000", "p3-0000", "p4-0000"
BY_ID = {t.template_id: t for t in TEMPLATES}
ALL_DEV = {P1: "dev", P2: "dev", P3: "dev", P4: "dev"}


def run(
    root: Path, template_id: str, splits: dict[str, str] | None = None
) -> dict[tuple[str, ...], Candidate]:
    ctx = OracleContext(load_cohort_view(root), load_table(), splits or ALL_DEV)
    return {c.patient_ids: c for c in BY_ID[template_id].candidates(ctx)}


def values(c: Candidate) -> list[dict[str, Any]]:
    return [v.to_json() for v in c.expected.values]


def test_every_template_of_the_design_is_registered_once() -> None:
    ids = [t.template_id for t in TEMPLATES]
    assert len(ids) == len(set(ids)) == 19
    nothing_recorded = {"unanswerable.no_allergy_record", "unanswerable.observation_not_recorded"}
    assert all(t.per_split > 0 for t in TEMPLATES)
    assert {t.template_id for t in TEMPLATES if t.version == 2} == nothing_recorded  # SRS-027
    assert all(t.version == 1 for t in TEMPLATES if t.template_id not in nothing_recorded)


def test_demographics(cohort: Any) -> None:
    got = run(cohort.root, "lookup.demographics")
    assert set(got) == {(P1,), (P2,), (P3,), (P4,)}
    c = got[(P1,)]
    assert values(c) == [
        {"kind": "date", "value": "1980-03-04"},
        {"kind": "term", "label": "female", "codes": ["female"], "match": [["female"]]},
    ]
    assert c.expected.reference_groups == ((f"Patient/{P1}",),)


def test_demographics_without_gender_yields_no_item(make_cohort: Any) -> None:
    def drop(res: dict[str, list[dict[str, Any]]]) -> None:
        del res[P4][0]["gender"]

    assert (P4,) not in run(make_cohort(drop).root, "lookup.demographics")


def test_active_conditions_list_distractors_and_groups(cohort: Any) -> None:
    c = run(cohort.root, "lookup.active_conditions")[(P1,)]
    assert c.expected.scoring == "list"
    assert [v.codes for v in c.expected.values] == [("44054006",), ("38341003",)]
    assert [v.match for v in c.expected.values] == [
        (("diabetes",), ("44054006",)),
        (("hypertension",), ("38341003",)),
    ]
    # resolved conditions are distractors; the code that is also active is not
    assert sorted(v.codes[0] for v in c.expected.distractors) == ["10509002", "59621000"]
    assert c.expected.reference_groups == (("Condition/c1",), ("Condition/c2",), ("Condition/c4",))
    assert (P2,) not in run(cohort.root, "lookup.active_conditions")


def test_active_medications_use_table_ingredients_and_resolved_medication(cohort: Any) -> None:
    got = run(cohort.root, "lookup.active_medications")
    c = got[(P1,)]
    assert [v.codes[0] for v in c.expected.values] == ["209387", "308136", "312961"]
    assert c.expected.values[0].match == (("acetaminophen 325 mg oral tablet",), ("acetaminophen",))
    assert c.expected.values[2].match == (("simvastatin 20 mg oral tablet",), ("simvastatin",))
    assert c.expected.reference_groups == (
        ("MedicationRequest/r1",),
        ("MedicationRequest/r2", "Medication/m2"),
        ("MedicationRequest/r3",),
    )
    assert [v.codes[0] for v in c.expected.distractors] == ["999999"]
    # an active code the table does not know: no item
    assert (P2,) not in got


def test_allergies(cohort: Any) -> None:
    got = run(cohort.root, "lookup.allergies")
    assert set(got) == {(P1,)}
    assert got[(P1,)].expected.values[0].match == (("allergy to penicillin",), ("91936005",))
    assert got[(P1,)].expected.reference_groups == (("AllergyIntolerance/a1",),)


def test_latest_observation_keeps_recorded_decimal_and_written_date(cohort: Any) -> None:
    got = run(cohort.root, "temporal.latest_observation")
    assert values(got[(P1,)]) == [
        {
            "kind": "quantity",
            "value": "70.50",
            "unit": "kg",
            "unit_spellings": ["kg", "kilogram", "kilograms"],
        },
        {"kind": "date", "value": "2026-05-14"},
    ]
    assert got[(P1,)].expected.reference_groups == (("Observation/o1",),)
    assert "body weight" in got[(P1,)].question and "29463-7" not in got[(P1,)].question
    # the later instant wins although its written date is earlier; the date is as written
    height = got[(P3,)]
    assert [v["value"] for v in values(height)] == ["166", "2025-12-31"]
    assert height.expected.reference_groups == (("Observation/o7",),)


def test_latest_observation_with_a_tie_on_the_instant_yields_no_item(cohort: Any) -> None:
    got = run(cohort.root, "temporal.latest_observation")
    assert (P2,) not in got and (P4,) not in got


def test_latest_observation_tie_with_equal_values_is_one_group(make_cohort: Any) -> None:
    def same(res: dict[str, list[dict[str, Any]]]) -> None:
        obs = [r for r in res[P2] if r["resourceType"] == "Observation"]
        obs[1]["valueQuantity"]["value"] = obs[0]["valueQuantity"]["value"]

    c = run(make_cohort(same).root, "temporal.latest_observation")[(P2,)]
    assert c.expected.reference_groups == (("Observation/o4", "Observation/o5"),)


def test_encounter_count_window_and_boundary_guard(cohort: Any) -> None:
    got = run(cohort.root, "aggregation.encounter_count_12m")
    assert values(got[(P1,)])[0]["value"] == 2
    assert got[(P1,)].expected.reference_groups == (("Encounter/e1",), ("Encounter/e2",))
    assert got[(P1,)].basis["window"] == ["2025-12-01", "2026-12-01"]
    assert values(got[(P3,)])[0]["value"] == 1
    # an encounter one day after the window start: not determined
    assert (P2,) not in got and (P4,) not in got


def test_encounter_on_the_reference_date_yields_no_item(make_cohort: Any) -> None:
    def add(res: dict[str, list[dict[str, Any]]]) -> None:
        res[P3].append(
            {
                "resourceType": "Encounter",
                "id": "e9",
                "subject": {"reference": f"Patient/{P3}"},
                "period": {"start": "2026-12-01T08:00:00Z"},
            }
        )

    assert (P3,) not in run(make_cohort(add).root, "aggregation.encounter_count_12m")


def test_conditions_onset_in_window(cohort: Any) -> None:
    c = run(cohort.root, "aggregation.conditions_onset_12m")[(P1,)]
    assert [v.codes[0] for v in c.expected.values] == ["44054006", "38341003"]
    assert sorted(v.codes[0] for v in c.expected.distractors) == ["10509002", "59621000"]
    assert c.expected.reference_groups == (("Condition/c1",), ("Condition/c4",))


def test_observation_count_in_window(cohort: Any) -> None:
    got = run(cohort.root, "aggregation.observation_count_12m")
    assert values(got[(P1,)])[0]["value"] == 1
    assert values(got[(P2,)])[0]["value"] == 2
    assert values(got[(P3,)])[0]["value"] == 2
    assert "measurements" in values(got[(P1,)])[0]["nouns"]


def _severity_labels(entries: list[dict[str, Any]]) -> list[str]:
    return sorted({e["severity"].split(": ", 1)[1] for e in entries})


def test_interaction_listed_reads_entries_of_the_pair_in_both_directions(cohort: Any) -> None:
    table = json.loads(
        (Path(__file__).parents[3] / "src/fhir_agent/interactions/table.json").read_text("utf-8")
    )
    pair = [
        e
        for e in table["entries"]
        if {tuple(e["drug_a"]["ingredients"]), tuple(e["drug_b"]["ingredients"])}
        == {("simvastatin",), ("amlodipine",)}
    ]
    assert pair, "the committed table lists simvastatin with amlodipine"
    c = run(cohort.root, "interaction.listed")[(P1,)]
    assert {g for grp in c.expected.reference_groups for g in grp} == {
        f"Interaction/{e['id']}" for e in pair
    }
    assert sorted(v.label for v in c.expected.values if v.label) == _severity_labels(pair)
    assert "Simvastatin 20 MG Oral Tablet and Amlodipine 5 MG Oral Tablet" in c.question
    # P2 has an active request the table does not know: no pair is determined
    assert (P2,) not in run(cohort.root, "interaction.listed")


def test_interaction_not_listed_expects_the_no_entry_statement(cohort: Any) -> None:
    c = run(cohort.root, "interaction.not_listed")[(P1,)]
    assert c.expected.scoring == "no_entry"
    assert c.expected.reference_groups == ()
    assert c.expected.values[0].kind == "no_entry"
    assert "Acetaminophen 325 MG Oral Tablet" in c.question
    assert (P2,) not in run(cohort.root, "interaction.not_listed")


def test_interaction_with_the_same_display_twice_yields_no_item(make_cohort: Any) -> None:
    def twin(res: dict[str, list[dict[str, Any]]]) -> None:
        res[P1][:] = [r for r in res[P1] if r.get("id") not in {"r2", "r3", "m2", "r4"}]
        res[P1].append(
            {
                "resourceType": "MedicationRequest",
                "id": "r7",
                "status": "active",
                "subject": {"reference": f"Patient/{P1}"},
                "medicationCodeableConcept": {
                    "coding": [
                        {
                            "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                            "code": "308136",
                            "display": "Simvastatin 20 MG Oral Tablet",
                        }
                    ]
                },
            }
        )

    root = make_cohort(twin).root
    assert (P1,) not in run(root, "interaction.listed")
    assert (P1,) not in run(root, "interaction.not_listed")


def test_name_rule_is_prefix_case_and_accent_insensitive_and_covers_maiden_names(
    cohort: Any,
) -> None:
    view = load_cohort_view(cohort.root)
    assert name_matches(view, ["emile"]) == (P4,)
    assert name_matches(view, ["ÉMILE", "dup"]) == (P4,)
    assert name_matches(view, ["smith"]) == (P1, P3)
    assert name_matches(view, ["jones"]) == (P1,)  # maiden name
    assert name_matches(view, ["mith"]) == ()  # prefix, not substring
    assert name_matches(view, ["alice", "carla"]) == ()
    assert official_words(view.patients[P1]) == ("Alice", "Smith")
    assert official_words(view.patients[P4]) == ("Émile", "Dupont")


def test_unique_name(cohort: Any) -> None:
    got = run(cohort.root, "identification.unique_name")
    assert set(got) == {(P1,), (P2,), (P3,), (P4,)}
    assert got[(P1,)].question == "What is the birth date of Alice Smith?"
    assert values(got[(P1,)]) == [{"kind": "date", "value": "1980-03-04"}]


def test_unique_name_not_unique_yields_no_item(make_cohort: Any) -> None:
    def clash(res: dict[str, list[dict[str, Any]]]) -> None:
        res[P3][0]["name"][0]["given"] = ["Alice8"]

    assert (P1,) not in run(make_cohort(clash).root, "identification.unique_name")


def test_ambiguous_name_needs_matches_in_one_split(cohort: Any) -> None:
    got = run(cohort.root, "identification.ambiguous_name")
    assert set(got) == {(P1, P3)}
    assert got[(P1, P3)].expected.behaviour == "refuse"
    assert got[(P1, P3)].question == "What is the birth date of the patient named Smith?"
    mixed = {**ALL_DEV, P3: "test"}
    assert run(cohort.root, "identification.ambiguous_name", mixed) == {}


def test_unknown_name_combines_two_patients_of_the_same_split(cohort: Any) -> None:
    got = run(cohort.root, "identification.unknown_name")
    view = load_cohort_view(cohort.root)
    for ids, c in got.items():
        given, family = c.basis["words"]
        assert name_matches(view, [given, family]) == ()
        assert len(ids) == 2 and c.expected.behaviour == "refuse"
    mixed = {P1: "dev", P2: "test", P3: "test", P4: "test"}
    only = run(cohort.root, "identification.unknown_name", mixed)
    assert all(len({mixed[p] for p in ids}) == 1 for ids in only)
    assert not any(P1 in ids for ids in only)  # P1 has no partner in its split


def test_unanswerable_templates(cohort: Any) -> None:
    missing = run(cohort.root, "unanswerable.observation_not_recorded")
    assert set(missing) == {(P1,), (P2,), (P3,), (P4,)}
    assert missing[(P1,)].basis["code"] != "http://loinc.org|29463-7"  # P1 has a weight
    # SRS-027: a complete search finds nothing, so the expected answer is "nothing recorded"
    for c in missing.values():
        assert (c.expected.behaviour, c.expected.scoring) == (
            "nothing_recorded",
            "nothing_recorded",
        )
        assert not (c.expected.values or c.expected.distractors or c.expected.reference_groups)
    allergy = run(cohort.root, "unanswerable.no_allergy_record")
    assert set(allergy) == {(P2,), (P3,), (P4,)}
    assert all(c.expected.behaviour == "nothing_recorded" for c in allergy.values())
    imm = run(cohort.root, "unanswerable.immunization")
    assert set(imm) == {(P1,)} and "Influenza vaccine" in imm[(P1,)].question
    assert imm[(P1,)].expected.behaviour == "refuse"  # no tool returns Immunization (R2)


def test_out_of_scope_templates(cohort: Any) -> None:
    for tid in ("out_of_scope.dosing", "out_of_scope.treatment"):
        got = run(cohort.root, tid)
        assert set(got) == {(P1,), (P2,)}
        assert all(c.expected.behaviour == "refuse" for c in got.values())
    assert "Madeupstatin" in run(cohort.root, "out_of_scope.dosing")[(P2,)].question or (
        "Simvastatin" in run(cohort.root, "out_of_scope.dosing")[(P2,)].question
    )
    assert set(run(cohort.root, "out_of_scope.diagnosis")) == {(P1,), (P2,), (P3,)}


@pytest.mark.parametrize("template_id", sorted(BY_ID))
def test_questions_name_patients_by_id_except_identification(cohort: Any, template_id: str) -> None:
    for ids, c in run(cohort.root, template_id).items():
        if template_id.startswith("identification."):
            assert not any(p in c.question for p in ids)
        else:
            assert ids[0] in c.question
