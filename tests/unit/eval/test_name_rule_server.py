"""The oracle's copy of the server's name rule against the loaded HAPI server (SRS-021).

The identification templates rely on ``name_matches`` agreeing with what ``search_patients``
returns on the loaded cohort; a difference would make an expected refusal or answer wrong.
Skipped when the server is not running (marker ``needs_fhir``).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from fhir_agent.fhir.client import FhirClient
from fhir_agent.tools.clinical import search_patients
from fhir_agent_eval.build import build_datasets
from fhir_agent_eval.cohort import load_cohort_view
from fhir_agent_eval.templates import name_matches, official_words

BUNDLES = Path(__file__).parents[3] / "data" / "bundles"


def _queries() -> list[list[str]]:
    view = load_cohort_view(BUNDLES)
    queries: list[list[str]] = []
    for record in view.patients.values():
        name = record.patient["name"][0]
        given = re.sub(r"\d+", "", name["given"][0])  # may hold a space: "Julio C..."
        family = re.sub(r"\d+", "", name["family"])
        if official_words(record) is None:
            queries.append([given, family])  # not used by any template, but the rule must agree
            continue
        queries += [
            [given],
            [family],
            [given, family],
            [given.upper(), family.lower()],
            [given[:3]],
            [family[:4]],
        ]
    # the words of every committed identification item, including the unknown-name pairs
    for item in build_datasets(BUNDLES).items:
        if item.category.value == "identification":
            queries.append(list(item.basis["words"]))
    return queries


@pytest.mark.needs_fhir
def test_name_rule_equals_search_patients_on_the_loaded_cohort(fhir_client: FhirClient) -> None:
    view = load_cohort_view(BUNDLES)
    checked = 0
    for words in _queries():
        result = search_patients(fhir_client, name=" ".join(words))
        assert result.error is None, words
        server = tuple(sorted(str(item["id"]) for item in result.items))
        assert server == name_matches(view, words), f"name search {words}"
        checked += 1
    assert checked > 300
