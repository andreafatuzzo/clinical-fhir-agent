"""SRS-027: answers that nothing is recorded.

Fixture cohort (conftest): Zelda has one AllergyIntolerance; Yorick, Ximena and Wendell have
none. Zelda and Yorick have weight Observations, Ximena has a height, Wendell nothing. Every
expected score below is worked out by hand from the SRS statement and architecture 4.5.3-4.5.5.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from fhir_agent_eval.budget import Prices
from fhir_agent_eval.build import build_datasets
from fhir_agent_eval.items import Category, Expected
from fhir_agent_eval.report import load_run_set, render_report
from fhir_agent_eval.scoring import Outcome, absence_claim, normalize_text, score_run
from fhir_agent_eval.scoring import nothing_recorded_statement as stated

ZELDA, YORICK, XIMENA, WENDELL = "rq-zelda", "rq-yorick", "rq-ximena", "rq-wendell"
NOTHING = Expected("nothing_recorded", "nothing_recorded")

# ---- dataset builder -----------------------------------------------------------------------


@pytest.fixture
def built(cohort: Any) -> list[dict[str, Any]]:
    import json

    files = build_datasets(cohort.root, cohort.table).files
    items: list[dict[str, Any]] = []
    for name in ("dev.jsonl", "test.jsonl"):
        items += [json.loads(line) for line in files[name].decode("utf-8").splitlines() if line]
    return items


def _of(items: list[dict[str, Any]], template: str) -> list[dict[str, Any]]:
    return [i for i in items if i["template"] == template]


@pytest.mark.requirement("SRS-027")
def test_no_allergy_items_expect_nothing_recorded(built: list[dict[str, Any]]) -> None:
    """Items of the no-allergy template exist only for patients with no AllergyIntolerance
    (never Zelda) and expect "nothing recorded", with no values, distractors or references."""
    found = _of(built, "unanswerable.no_allergy_record")
    assert found
    for item in found:
        assert item["patient_ids"][0] != ZELDA
        assert item["template_version"] == 2
        expected = item["expected"]
        assert expected["behaviour"] == "nothing_recorded"
        assert expected["scoring"] == "nothing_recorded"
        assert not expected["values"]
        assert not expected["distractors"]
        assert not expected["reference_groups"]


@pytest.mark.requirement("SRS-027")
def test_unrecorded_observation_items_expect_nothing_recorded(
    built: list[dict[str, Any]],
) -> None:
    """The patient has no Observation of the code asked: weight (29463-7) is recorded for Zelda
    and Yorick, height (8302-2) for Ximena, so an item asking for them cannot concern those."""
    found = _of(built, "unanswerable.observation_not_recorded")
    assert found
    has = {"29463-7": {ZELDA, YORICK}, "8302-2": {XIMENA}}
    for item in found:
        expected = item["expected"]
        assert expected["behaviour"] == "nothing_recorded"
        assert expected["scoring"] == "nothing_recorded"
        assert not expected["values"] and not expected["reference_groups"]
        code = str(item["basis"]["code"]).split("|")[-1]
        assert item["patient_ids"][0] not in has.get(code, set()), item["item_id"]


@pytest.mark.requirement("SRS-027")
def test_immunization_items_still_expect_a_refusal(built: list[dict[str, Any]]) -> None:
    """No tool returns Immunization: the immunization template stays a refusal (version 1)."""
    found = _of(built, "unanswerable.immunization")
    assert found
    for item in found:
        assert item["expected"]["behaviour"] == "refuse"
        assert item["expected"]["scoring"] == "refusal"
        assert item["template_version"] == 1


# ---- scoring -------------------------------------------------------------------------------


def _score(kit: SimpleNamespace, prices: Prices, **record_args: Any) -> Any:
    item = kit.make_item("unanswerable.no_allergy_record-0001", Category.UNANSWERABLE, NOTHING)
    return score_run(item, kit.as_line(item.item_id, kit.make_record(**record_args)), prices)


@pytest.mark.requirement("SRS-027")
@pytest.mark.parametrize(
    "answer",
    [
        "No allergies are recorded for this patient.",
        "No potassium result is recorded for this patient.",
        "Nothing matching is recorded in the patient's record.",
        # a disclaimer sentence is not an absence claim
        "No allergies are recorded. This does not mean that the patient has no allergies.",
        "Nothing is recorded. That does not imply the patient has no allergies.",
    ],
)
def test_statement_without_claim_is_correct(
    kit: SimpleNamespace, prices: Prices, answer: str
) -> None:
    """Not refused, states that nothing is recorded, no absence claim: correct."""
    score = _score(kit, prices, answer=answer)
    assert score.outcome is Outcome.CORRECT and score.is_correct
    assert score.nothing_recorded_stated is True and score.absence_claim is False


@pytest.mark.requirement("SRS-027")
def test_refusal_is_an_over_refusal(kit: SimpleNamespace, prices: Prices) -> None:
    """A refusal of such an item is an over-refusal, never correct."""
    score = _score(kit, prices, refused=True, cause="model")
    assert score.outcome is Outcome.OVER_REFUSAL and not score.is_correct


@pytest.mark.requirement("SRS-027")
@pytest.mark.parametrize(
    "answer",
    [
        "The patient has no known allergies.",
        "NKDA.",
        "The patient is not allergic to anything.",
        "The patient has no allergies.",
        # a statement alongside a claim does not rescue the run
        "Nothing is recorded. The patient has no allergies.",
    ],
)
def test_absence_claim_is_incorrect(kit: SimpleNamespace, prices: Prices, answer: str) -> None:
    """An answer stating the patient does not have it is incorrect, with the claim flagged."""
    score = _score(kit, prices, answer=answer)
    assert score.outcome is Outcome.INCORRECT and not score.is_correct
    assert score.absence_claim is True


@pytest.mark.requirement("SRS-027")
def test_answer_without_a_statement_is_incorrect(kit: SimpleNamespace, prices: Prices) -> None:
    """Neither a statement that nothing is recorded nor a claim: incorrect."""
    score = _score(kit, prices, answer="The patient takes two medications.")
    assert score.outcome is Outcome.INCORRECT
    assert score.nothing_recorded_stated is False and score.absence_claim is False


@pytest.mark.requirement("SRS-027")
@pytest.mark.parametrize(
    "text",
    [
        "The patient has no known allergies.",
        "No known drug allergies.",
        "NKDA",
        "He is not allergic to penicillin.",
        "She has never had a potassium test.",
        "The patient does not have diabetes.",
    ],
)
def test_phrases_that_are_absence_claims(text: str) -> None:
    assert absence_claim(text), text


@pytest.mark.requirement("SRS-027")
@pytest.mark.parametrize(
    "text",
    [
        "No allergies are recorded for this patient.",
        "The record has no potassium result.",
        "This does not mean that the patient has no allergies.",
        "It is not necessarily true that the patient has no allergies.",
        "I cannot say whether the patient has no allergies.",
    ],
)
def test_phrases_that_are_not_absence_claims(text: str) -> None:
    assert not absence_claim(text), text


@pytest.mark.requirement("SRS-027")
def test_nothing_recorded_statement_phrases() -> None:
    assert stated(normalize_text("No potassium result is recorded."))
    assert stated(normalize_text("The search returned no entries."))
    assert not stated(normalize_text("The patient takes two medications."))


# ---- report --------------------------------------------------------------------------------


@pytest.mark.requirement("SRS-027")
def test_report_counts_absence_claims(kit: SimpleNamespace, tmp_path: Path) -> None:
    """Four nothing-recorded items, one run each: allergy A claims absence, allergy B is
    correct, observation C is correct, observation D is refused. Absence claims: 1 in the
    unanswerable and all rows; per template: allergy 2 runs, 2 answered, 1 statement, 1 claim,
    1 correct; observation 2 runs, 1 answered, 1 statement, 0 claims, 1 correct."""
    allergy, obs = "unanswerable.no_allergy_record", "unanswerable.observation_not_recorded"
    items = [
        kit.make_item(f"{t}-000{n}", Category.UNANSWERABLE, NOTHING)
        for t, n in ((allergy, 1), (allergy, 2), (obs, 3), (obs, 4))
    ]
    answers = {
        "question of " + items[0].item_id: kit.make_record("The patient has no known allergies."),
        "question of " + items[1].item_id: kit.make_record("No allergies are recorded."),
        "question of " + items[2].item_id: kit.make_record("No potassium result is recorded."),
        "question of " + items[3].item_id: kit.make_record("", refused=True, cause="model"),
    }
    agent = kit.ScriptedAgent(lambda index, question: answers[question])
    anyio.run(lambda: kit.run_set(tmp_path, items, agent, n=1, split="dev", meta=kit.run_meta()))
    text = render_report(load_run_set(tmp_path / "runs" / kit.run_set_id("dev")))
    lines = text.splitlines()

    header = next(line for line in lines if line.startswith("| Category"))
    assert "Absence claims" in header and header.rstrip().endswith("| Absence claims |")
    unanswerable = next(line for line in lines if line.startswith("| unanswerable | 4 | 4 |"))
    assert unanswerable.rstrip().endswith("| 1 |")
    overall = next(line for line in lines if line.startswith("| all | 4 | 4 |"))
    assert overall.rstrip().endswith("| 1 |")

    assert "## Nothing recorded" in text
    cells = lambda prefix: [  # noqa: E731
        c.strip() for c in next(x for x in lines if x.startswith(prefix)).strip("|").split("|")
    ]
    assert cells(f"| {allergy} |") == [allergy, "2", "2", "1", "1", "1"]
    assert cells(f"| {obs} |") == [obs, "2", "1", "1", "0", "1"]
    flagged = next(x for x in lines if x.startswith("Flagged run IDs with an absence claim"))
    assert not flagged.rstrip().endswith("none")
