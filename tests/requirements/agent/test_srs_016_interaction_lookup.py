"""SRS-016: check_interaction answers from a curated, digest-checked table; no entry is never 'no interaction'."""

from __future__ import annotations

import hashlib
import json
from importlib import resources

import anyio
import pytest
from mcp import Client

from fhir_agent.interactions.table import TABLE_SHA256, InteractionTableError, load_table
from fhir_agent.mcp_server.server import build_server


@pytest.fixture
def interact(fake, fixture_table):
    """``interact(a, b)`` -> ``(is_error, envelope)`` through the MCP server on the fixture table."""

    def go(a, b):
        async def run():
            async with Client(build_server(fake.reader(), table=fixture_table.table)) as c:
                res = await c.call_tool("check_interaction", {"drug_a": a, "drug_b": b})
                return bool(res.is_error), json.loads(res.content[0].text)

        return anyio.run(run)

    return go


def _assert_entry(env):
    assert env["status"] == "ok"
    assert env["total"] == 1
    (item,) = env["items"]
    assert item["reference"] == "Interaction/warf-asa"
    assert item["id"] == "warf-asa"
    assert item["interaction"] == "Increased bleeding risk"
    assert item["severity"] == "High"
    assert item["source"]["citation"] == "Test Source 2020"
    assert item["source"]["location"] == "Table 2, row 4"
    assert item["source"]["url"] == "https://example.test/src1"
    assert item["table_version"] == "9.8.7"


@pytest.mark.requirement("SRS-016")
def test_listed_pair_returns_entry_with_reference_and_source(interact, fake):
    """A listed pair returns the entry, its Interaction/<id> reference and its source."""
    is_error, env = interact("warfarin", "aspirin")
    assert is_error is False
    _assert_entry(env)
    assert fake.requests == []


@pytest.mark.requirement("SRS-016")
def test_listed_pair_in_either_order_returns_the_same_entry(interact):
    """Swapping the two inputs returns the same entry."""

    def entries(a, b):
        # matched_ingredients lists "from input a, from input b" so it follows the input order
        return [
            {k: v for k, v in i.items() if k != "matched_ingredients"}
            for i in interact(a, b)[1]["items"]
        ]

    assert entries("warfarin", "aspirin") == entries("aspirin", "warfarin") != []


@pytest.mark.requirement("SRS-016")
@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Warfarin Sodium 5 MG Oral Tablet", "Aspirin 81 MG Delayed Release Oral Tablet"),
        ("COUMADIN", "acetylsalicylic acid"),
        ("11289", "1191"),
        ("1191", "warfarin"),
    ],
)
def test_recorded_display_synonym_and_rxnorm_code_forms_match(interact, a, b):
    """Recorded display texts, synonyms and RxNorm ingredient codes reach the same entry."""
    _assert_entry(interact(a, b)[1])
    _assert_entry(interact(b, a)[1])


@pytest.mark.requirement("SRS-016")
@pytest.mark.parametrize(
    ("a", "b"),
    [("warfarin", "simvastatin"), ("aspirin", "amlodipine"), ("warfarin", "warfarin")],
)
def test_unlisted_pair_returns_the_no_entry_statement(interact, a, b):
    """Known drugs without an entry: ok, no items, the exact no-entry statement."""
    is_error, env = interact(a, b)
    assert is_error is False
    assert env["status"] == "ok"
    assert env["items"] == []
    assert env["total"] == 0
    expected = (
        f'no entry in the curated table (version 9.8.7) for "{a}" and "{b}". '
        "This does not mean that the drugs do not interact: "
        "the table lists only selected pairs."
    )
    assert env["message"] == expected


@pytest.mark.requirement("SRS-016")
def test_unknown_drug_is_named_in_the_no_entry_statement(interact):
    """An input matching no ingredient of the table is named; the result is still no entry."""
    _, env = interact("warfarin", "unobtainium")
    assert env["items"] == []
    msg = env["message"]
    assert 'no entry in the curated table (version 9.8.7) for "warfarin" and "unobtainium".' in msg
    assert '"unobtainium" matches no ingredient of the table.' in msg
    assert '"warfarin" matches no ingredient' not in msg


@pytest.mark.requirement("SRS-016")
@pytest.mark.parametrize("pair", [("warfarin", "simvastatin"), ("x", "y")])
def test_no_entry_is_never_worded_as_no_interaction(interact, pair):
    """The no-entry result never states that there is no interaction or that the pair is safe."""
    _, env = interact(*pair)
    text = json.dumps(env).lower()
    assert "no interaction" not in text.replace("do not interact", "")
    assert "safe" not in text
    assert "no known interaction" not in text
    assert "does not interact" not in text


@pytest.mark.requirement("SRS-016")
def test_table_whose_digest_does_not_match_is_rejected(fixture_table):
    """A table file changed after its digest was recorded fails to load, naming the file."""
    raw = fixture_table.path.read_bytes()
    fixture_table.path.write_bytes(raw.replace(b"High", b"Low "))
    with pytest.raises(InteractionTableError) as info:
        load_table(fixture_table.path, fixture_table.digest)
    assert str(fixture_table.path.name) in str(info.value)


@pytest.mark.requirement("SRS-016")
def test_table_with_the_right_digest_loads(fixture_table):
    """The unmodified fixture loads with its own digest."""
    assert load_table(fixture_table.path, fixture_table.digest) is not None


@pytest.mark.requirement("SRS-016")
def test_committed_table_matches_its_recorded_digest():
    """The packaged table.json hashes to the constant recorded in the code."""
    raw = resources.files("fhir_agent.interactions").joinpath("table.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == TABLE_SHA256


@pytest.mark.requirement("SRS-016")
def test_committed_table_answers_no_entry_for_any_pair(fake):
    """Whatever the committed table lists, a pair it lacks is reported as no entry, not as safe."""

    async def run():
        async with Client(build_server(fake.reader())) as c:
            res = await c.call_tool("check_interaction", {"drug_a": "qqq", "drug_b": "zzz"})
            return json.loads(res.content[0].text)

    env = anyio.run(run)
    assert env["items"] == []
    assert "no entry in the curated table" in json.dumps(env)
