"""Unit tests: interaction table, matching, check_interaction, eighth tool, exit code 3."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client

from fhir_agent.interactions.table import (
    TABLE_SHA256,
    InteractionTableError,
    ingredients_of,
    load_table,
    lookup,
    normalize_drug_text,
    parse_table,
)
from fhir_agent.mcp_server.__main__ import main as server_main
from fhir_agent.mcp_server.server import TOOL_NAMES, build_server
from fhir_agent.tools.interaction import check_interaction

DATA: dict[str, Any] = {
    "table_version": "1.2.3",
    "sources": {
        "s1": {
            "citation": "Doe 2020",
            "url": "https://example.test/s1",
            "licence": "CC0",
            "accessed": "2026-01-02",
            "set_id": "0123abcd-0123-4abc-8def-0123456789ab",
            "spl_version": "3",
            "effective_time": "20250101",
        }
    },
    "ingredients": {
        "warfarin": {"rxnorm_codes": ["11289"], "synonyms": ["coumadin"]},
        "aspirin": {"rxnorm_codes": ["1191"], "synonyms": ["acetylsalicylic acid"]},
        "estradiol": {"rxnorm_codes": ["4083"], "synonyms": []},
        "ethinyl estradiol": {"rxnorm_codes": ["4124"], "synonyms": []},
        "oxycodone": {"rxnorm_codes": ["7804"], "synonyms": []},
    },
    "entries": [
        {
            "id": "warf-asa",
            "drug_a": {"label": "Warfarin", "ingredients": ["warfarin"]},
            "drug_b": {"label": "Aspirin", "ingredients": ["aspirin"]},
            "interaction": "Bleeding risk",
            "severity": "label section: Warnings",
            "source": "s1",
            "source_location": "Table 2, row 4",
            "added_in": "1.0.0",
        }
    ],
}


def write(tmp_path: Path, data: Any) -> tuple[Path, str]:
    path = tmp_path / "table.json"
    raw = json.dumps(data, indent=1).encode()
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


@pytest.fixture
def table(tmp_path: Path) -> Any:
    path, digest = write(tmp_path, DATA)
    return load_table(path, digest)


def test_committed_table_matches_its_digest() -> None:
    committed = load_table()  # raises on a digest mismatch
    assert committed.table_version == "1.0.0"
    assert len(committed.entries) == 15
    assert all(e.source in committed.sources for e in committed.entries)
    assert len(TABLE_SHA256) == 64


def test_digest_mismatch_names_file_and_digests(tmp_path: Path) -> None:
    path, digest = write(tmp_path, DATA)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(InteractionTableError) as info:
        load_table(path, digest)
    assert str(path) in str(info.value) and digest in str(info.value)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(InteractionTableError):
        load_table(tmp_path / "nope.json", "0" * 64)


def _mutated(**changes: Any) -> dict[str, Any]:
    data = deepcopy(DATA)
    data.update(changes)
    return data


def _entry(**changes: Any) -> dict[str, Any]:
    entry = deepcopy(DATA["entries"][0])
    entry.update(changes)
    return _mutated(entries=[entry])


@pytest.mark.parametrize(
    "data",
    [
        _mutated(table_version="1.0"),
        _mutated(extra=1),
        _mutated(sources={"s1": {"citation": "x"}}),
        _mutated(sources={"s1": {**DATA["sources"]["s1"], "accessed": "yesterday"}}),
        _mutated(sources={"s1": {**DATA["sources"]["s1"], "licence": " "}}),
        _mutated(ingredients={"Warfarin": {"rxnorm_codes": ["1"], "synonyms": []}}),
        _mutated(
            ingredients={
                "a": {"rxnorm_codes": ["1"], "synonyms": ["b"]},
                "b": {"rxnorm_codes": ["2"], "synonyms": []},
            }
        ),
        _entry(id="Bad Id"),
        _entry(source="nope"),
        _entry(added_in="x"),
        _entry(severity=""),
        _entry(severity="High"),
        _mutated(sources={"s1": {**DATA["sources"]["s1"], "set_id": "ABC"}}),
        _mutated(sources={"s1": {**DATA["sources"]["s1"], "spl_version": "v3"}}),
        _mutated(sources={"s1": {**DATA["sources"]["s1"], "effective_time": "2025-01-01"}}),
        _mutated(ingredients={"warfarin": {"rxnorm_codes": [], "synonyms": []}}),
        _mutated(ingredients={"warfarin": {"rxnorm_codes": ["1", "1"], "synonyms": []}}),
        _mutated(ingredients={"warfarin": {"rxnorm_codes": ["x"], "synonyms": []}}),
        _entry(drug_a={"label": "W", "ingredients": ["unknown"]}),
        _entry(drug_a={"label": "W", "ingredients": []}),
        _entry(extra="x"),
        _mutated(entries=[DATA["entries"][0], DATA["entries"][0]]),
    ],
)
def test_validation_rules(data: dict[str, Any]) -> None:
    with pytest.raises(InteractionTableError):
        parse_table(data)


def test_normalize_drug_text() -> None:
    assert (
        normalize_drug_text("  " + chr(0xFF37) + "arfarin-Sodium, 5 MG/ml ")
        == "warfarin sodium 5 mg ml"
    )


def test_ingredients_of_variants(table: Any) -> None:
    assert ingredients_of(table, "Coumadin 5 MG Oral Tablet") == {"warfarin"}
    assert ingredients_of(table, "11289") == {"warfarin"}
    assert ingredients_of(table, "warfarin / ASPIRIN 81 mg") == {"warfarin", "aspirin"}
    assert ingredients_of(table, "warfarinx") == frozenset()
    assert ingredients_of(table, "") == frozenset()


def test_longest_match_masks_shorter_name(table: Any) -> None:
    assert ingredients_of(table, "Ethinyl Estradiol 0.03 MG") == {"ethinyl estradiol"}
    assert ingredients_of(table, "ethinyl estradiol and estradiol") == {
        "ethinyl estradiol",
        "estradiol",
    }


def test_lookup_is_order_independent(table: Any) -> None:
    forward = lookup(table, "warfarin", "aspirin")
    assert [e.id for e in forward] == ["warf-asa"]
    assert lookup(table, "Aspirin 81 MG", "Coumadin") == forward
    assert lookup(table, "warfarin", "estradiol") == ()
    assert lookup(table, "warfarin", "warfarin") == ()


def test_check_interaction_hit(table: Any) -> None:
    result = check_interaction(table, "aspirin", "coumadin")
    body = result.to_json()
    assert body["status"] == "ok" and body["total"] == 1 and body["patient_id"] is None
    assert body["limit"] == 50 and body["filters"] == {"drug_a": "aspirin", "drug_b": "coumadin"}
    assert body["items"][0] == {
        "reference": "Interaction/warf-asa",
        "id": "warf-asa",
        "drug_a": "Warfarin",
        "drug_b": "Aspirin",
        "matched_ingredients": ["aspirin", "warfarin"],
        "interaction": "Bleeding risk",
        "severity": "label section: Warnings",
        "source": {
            "citation": "Doe 2020",
            "location": "Table 2, row 4",
            "url": "https://example.test/s1",
        },
        "table_version": "1.2.3",
    }
    assert body["message"].startswith("1 entry in the curated table (version 1.2.3)")


def test_check_interaction_no_entry_statement(table: Any) -> None:
    body = check_interaction(table, "warfarin", "mystery").to_json()
    assert body["status"] == "ok" and body["items"] == [] and body["complete"] is True
    assert body["message"] == (
        'no entry in the curated table (version 1.2.3) for "warfarin" and "mystery". '
        "This does not mean that the drugs do not interact: the table lists only selected "
        'pairs. "mystery" matches no ingredient of the table.'
    )


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201, 5, None])
def test_check_interaction_invalid_arguments(table: Any, bad: Any) -> None:
    body = check_interaction(table, bad, "aspirin").to_json()
    assert body["status"] == "error" and body["error"]["cause"] == "invalid_argument"
    assert body["items"] == []


def test_server_registers_eight_tools_and_calls_check_interaction(table: Any) -> None:
    class NoFhir:
        def search(self, *args: object, **kwargs: object) -> object:
            raise AssertionError("check_interaction must not read FHIR")

    async def go() -> tuple[list[str], str]:
        async with Client(build_server(NoFhir(), table=table)) as client:  # type: ignore[arg-type]
            names = [t.name for t in (await client.list_tools()).tools]
            res = await client.call_tool(
                "check_interaction", {"drug_a": "warfarin", "drug_b": "aspirin"}
            )
            return names, res.content[0].text  # type: ignore[union-attr]

    names, text = anyio.run(go)
    assert len(TOOL_NAMES) == 8 and sorted(names) == sorted(TOOL_NAMES)
    assert "check_interaction" in names
    assert json.loads(text)["items"][0]["reference"] == "Interaction/warf-asa"


def test_server_main_exits_3_on_invalid_table(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object, **__: object) -> None:
        raise InteractionTableError("invalid")

    monkeypatch.setattr("fhir_agent.mcp_server.__main__.load_table", broken)
    assert server_main([]) == 3
