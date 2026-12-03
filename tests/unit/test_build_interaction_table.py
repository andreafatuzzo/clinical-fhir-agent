"""Unit tests of scripts/build_interaction_table.py: no network (httpx.MockTransport).

The label texts are invented. Design: architecture section 4.3.11, SRS-020.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_interaction_table.py"
SET_X = "11111111-1111-4111-8111-111111111111"
SET_Y = "22222222-2222-4222-8222-222222222222"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_interaction_table", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_interaction_table"] = module
    spec.loader.exec_module(module)
    return module


bit = _load()


def label(
    set_id: str,
    rxcui: str,
    substance: str,
    *,
    effective: str = "20250101",
    app: str = "NDA000001",
    **fields: list[str],
) -> dict[str, Any]:
    return {
        "set_id": set_id,
        "id": "id-" + set_id[:4],
        "version": "3",
        "effective_time": effective,
        "openfda": {
            "brand_name": [substance.title() + "ex"],
            "generic_name": [substance],
            "manufacturer_name": ["Acme"],
            "application_number": [app],
            "product_type": ["HUMAN PRESCRIPTION DRUG"],
            "route": ["ORAL"],
            "substance_name": [substance.upper()],
            "rxcui": [rxcui],
            "spl_id": ["dropped"],
        },
        **fields,
    }


LABEL_X = label(
    SET_X,
    "111",
    "drugx",
    warnings=["Intro sentence. Another sentence. Do not take with Drugy. It raises blood levels."],
    description=["Drugx is a widget inhibitor drug."],
)
LABEL_Y = label(
    SET_Y,
    "222",
    "drugy",
    effective="20240101",
    app="ANDA000002",
    description=["Drugy is a widget blocker, a class of drugs."],
)


def bundle(statuses: tuple[str, ...] = ("active", "active", "stopped")) -> dict[str, Any]:
    codes = [("111", "Drugx 5 MG Oral Tablet"), ("222", "Drugy 10 MG Oral Tablet"), ("333", "Zed")]
    entries = []
    for n, (status, (code, display)) in enumerate(zip(statuses, codes, strict=True)):
        entries.append(
            {
                "resource": {
                    "resourceType": "MedicationRequest",
                    "id": f"mr{n}",
                    "status": status,
                    "medicationCodeableConcept": {
                        "coding": [
                            {
                                "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                                "code": code,
                                "display": display,
                            }
                        ]
                    },
                }
            }
        )
    return {"resourceType": "Bundle", "entry": entries}


def config() -> dict[str, Any]:
    return {
        "products": {
            "111": {"ingredients": ["drugx"], "fallback": None},
            "222": {"ingredients": ["drugy"], "fallback": None},
        },
        "ingredients": {"drugx": {"synonyms": []}, "drugy": {"synonyms": ["ypsilon"]}},
        "classes": {
            "widget blockers": {
                "phrases": ["widget blocker"],
                "members": {"drugy": {"set_id": SET_Y, "basis": "a widget blocker"}},
            }
        },
    }


def make_root(tmp_path: Path, cfg: dict[str, Any] | None = None) -> Path:
    (tmp_path / "data" / "bundles").mkdir(parents=True)
    (tmp_path / "data" / "bundles" / "patient-a.json").write_text(json.dumps(bundle()))
    (tmp_path / "data" / "bundles" / "manifest.json").write_text("{}")
    (tmp_path / "data" / "interactions").mkdir(parents=True)
    (tmp_path / "data" / "interactions" / "config.json").write_text(json.dumps(cfg or config()))
    (tmp_path / "src" / "fhir_agent" / "interactions").mkdir(parents=True)
    return tmp_path


def fda_transport(
    table: dict[str, dict[str, Any] | None], seen: list[str] | None = None
) -> httpx.MockTransport:
    """Answers by exact search text: a label, or NOT_FOUND."""

    def handler(request: httpx.Request) -> httpx.Response:
        search = request.url.params["search"]
        if seen is not None:
            seen.append(search)
        found = table.get(search)
        if found is None:
            return httpx.Response(
                404, json={"error": {"code": "NOT_FOUND", "message": "No matches found!"}}
            )
        return httpx.Response(
            200, json={"meta": {"last_updated": "2026-12-03"}, "results": [found]}
        )

    return httpx.MockTransport(handler)


STANDARD = {
    'openfda.rxcui:"111" AND openfda.application_number:NDA*': LABEL_X,
    'openfda.rxcui:"222" AND openfda.application_number:ANDA*': LABEL_Y,
}


def run(root: Path, *argv: str, transport: httpx.BaseTransport | None = None) -> int:
    return int(
        bit.main(
            list(argv), root=root, transport=transport, sleep=lambda s: None, today="2026-12-03"
        )
    )


def fetched_root(tmp_path: Path) -> Path:
    root = make_root(tmp_path)
    assert run(root, "fetch", transport=fda_transport(STANDARD)) == 0
    return root


def write_review(root: Path, decisions: dict[str, Any]) -> None:
    review = {"reviewer": "owner", "decisions": decisions}
    (root / "data" / "interactions" / "review.json").write_text(json.dumps(review))


def candidates(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (root / "data/interactions/candidates.json").read_text(encoding="utf-8")
    )
    return data


def accept_all(root: Path) -> None:
    decisions = {}
    for group in candidates(root)["groups"]:
        decisions[group["id"]] = {
            "decision": "accept",
            "sentences": [c["id"] for c in group["candidates"]],
            "reviewed_on": "2026-12-03",
            "note": "",
        }
    write_review(root, decisions)


# ------------------------------------------------------------------ sentences and terms


def test_split_sentences_collapses_whitespace_and_keeps_text() -> None:
    text = "First one.  Second\n one! (Third) 4 is next? lowercase stays. End"
    assert bit.split_sentences(text) == [
        "First one.",
        "Second one!",
        "(Third) 4 is next? lowercase stays.",
        "End",
    ]
    assert bit.split_sentences("  ") == []


def test_partner_terms_synonyms_plural_and_self_class_exclusion() -> None:
    cfg = config()
    cfg["ingredients"]["drugz"] = {"synonyms": []}
    cfg["classes"]["widget blockers"]["members"]["drugz"] = {"set_id": SET_Y, "basis": "x"}
    terms = bit.partner_terms(cfg, "drugy", frozenset({"drugx"}))
    assert {"drugy", "drugys", "ypsilon", "ypsilons", "widget blocker", "widget blockers"} <= set(
        terms
    )
    assert terms == sorted(terms, key=lambda t: (-len(t), t))
    # the label's own product is a member of the class: the class phrases are dropped
    own = bit.partner_terms(cfg, "drugy", frozenset({"drugz"}))
    assert "widget blocker" not in own and "drugy" in own


def test_written_form_keeps_label_spelling() -> None:
    assert bit.written_form("Avoid NSAIDs, such as x.", "nsaids") == "NSAIDs"
    assert bit.written_form("Use non-steroidal drugs.", "non steroidal") == "non-steroidal"
    assert bit.written_form("nothing here", "term") == "term"


# ------------------------------------------------------------------ selection


def _lab(set_id: str, effective: str) -> dict[str, Any]:
    return label(set_id, "1", "d", effective=effective)


def test_select_latest_then_smallest_set_id() -> None:
    results = [_lab("b", "20250101"), _lab("a", "20250101"), _lab("c", "20240101")]
    assert bit.select_label(results, lambda r: True)["set_id"] == "a"
    assert bit.select_label([], lambda r: True) is None
    assert bit.select_label(results, lambda r: r["set_id"] == "c")["set_id"] == "c"


def test_full_page_with_one_date_is_undecidable() -> None:
    results = [_lab(str(n), "20250101") for n in range(10)]
    with pytest.raises(bit.BuildError) as info:
        bit.select_label(results, lambda r: True)
    assert info.value.code == 5


def test_nda_preferred_over_newer_anda_and_not_found_goes_to_next_step(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    newer_anda = label(SET_Y, "111", "drugx", effective="20260101", app="ANDA000009")
    table = {
        'openfda.rxcui:"111" AND openfda.application_number:NDA*': LABEL_X,
        'openfda.rxcui:"111" AND openfda.application_number:ANDA*': newer_anda,
        'openfda.rxcui:"222" AND openfda.application_number:ANDA*': LABEL_Y,
    }
    seen: list[str] = []
    assert run(root, "fetch", transport=fda_transport(table, seen)) == 0
    index = json.loads((root / "data/interactions/labels/index.json").read_text(encoding="utf-8"))
    assert index["111"] == {"set_id": SET_X, "step": "rxcui", "query_date": "2026-12-03"}
    assert index["222"]["set_id"] == SET_Y
    # NDA found for 111: one request; 222 tried NDA, BLA (not found) then ANDA
    assert seen == [
        'openfda.rxcui:"111" AND openfda.application_number:NDA*',
        'openfda.rxcui:"222" AND openfda.application_number:NDA*',
        'openfda.rxcui:"222" AND openfda.application_number:BLA*',
        'openfda.rxcui:"222" AND openfda.application_number:ANDA*',
    ]
    snap = json.loads((root / f"data/interactions/labels/{SET_X}.json").read_text(encoding="utf-8"))
    assert list(snap) == [
        "set_id",
        "id",
        "version",
        "effective_time",
        "openfda",
        "sections",
        "retrieval",
    ]
    assert "spl_id" not in snap["openfda"]
    assert snap["retrieval"]["step"] == 1 and snap["retrieval"]["query_date"] == "2026-12-03"


def test_step_four_keeps_only_other_applications(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    anda = label(SET_Y, "222", "drugy", app="ANDA000002")
    otc = label(SET_X, "222", "drugy", effective="20200101", app="M013")
    table = {
        'openfda.rxcui:"111" AND openfda.application_number:NDA*': LABEL_X,
        'openfda.rxcui:"222"': anda,
    }
    assert run(root, "fetch", transport=fda_transport(table)) == 0
    index = json.loads((root / "data/interactions/labels/index.json").read_text(encoding="utf-8"))
    assert index["222"]["set_id"] is None and index["222"]["step"] == "none"
    table['openfda.rxcui:"222"'] = otc
    assert run(root, "fetch", transport=fda_transport(table)) == 0
    index = json.loads((root / "data/interactions/labels/index.json").read_text(encoding="utf-8"))
    assert index["222"]["set_id"] == SET_X


def test_fallback_keeps_single_substance_labels(tmp_path: Path) -> None:
    cfg = config()
    cfg["products"]["222"]["fallback"] = {"generic_name": "drugy", "route": "ORAL"}
    root = make_root(tmp_path, cfg)
    base = 'openfda.generic_name:"drugy" AND openfda.route:"ORAL"'
    combo = label(SET_Y, "999", "drugy", app="NDA000007")
    combo["openfda"]["substance_name"] = ["DRUGY", "OTHER"]
    table = {
        'openfda.rxcui:"111" AND openfda.application_number:NDA*': LABEL_X,
        base + " AND openfda.application_number:NDA*": combo,
        base + " AND openfda.application_number:ANDA*": LABEL_Y,
    }
    assert run(root, "fetch", transport=fda_transport(table)) == 0
    index = json.loads((root / "data/interactions/labels/index.json").read_text(encoding="utf-8"))
    assert index["222"] == {"set_id": SET_Y, "step": "fallback", "query_date": "2026-12-03"}


def test_throttle_waits_between_requests() -> None:
    sleeps: list[float] = []
    now = [0.0]
    throttle = bit.Throttle(sleeps.append, clock=lambda: now[0])
    throttle.wait()
    now[0] = 0.2
    throttle.wait()
    assert sleeps == [pytest.approx(0.3)]


# ------------------------------------------------------------------ exit codes 3 and 4


def test_openfda_errors_exit_4(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    for response in (
        httpx.Response(500, json={}),
        httpx.Response(404, json={"error": {"code": "OTHER"}}),
        httpx.Response(200, json={"meta": {}, "results": "x"}),
        httpx.Response(200, text="not json"),
    ):
        assert run(root, "fetch", transport=httpx.MockTransport(lambda r, x=response: x)) == 4

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert run(root, "fetch", transport=httpx.MockTransport(boom)) == 4


def test_undecidable_page_exits_5(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    page = [_lab(f"{n}", "20250101") for n in range(10)]
    for item in page:
        item["openfda"]["rxcui"] = ["111"]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"meta": {"last_updated": "x"}, "results": page})

    assert run(root, "fetch", transport=httpx.MockTransport(handler)) == 5


def test_config_errors_exit_3(tmp_path: Path) -> None:
    no_product = config()
    del no_product["products"]["222"]
    extra = config()
    extra["products"]["444"] = {"ingredients": ["drugx"], "fallback": None}
    wrong_name = config()
    wrong_name["products"]["222"]["ingredients"] = ["drugx"]
    not_normalized = config()
    not_normalized["ingredients"]["drugx"]["synonyms"] = ["Drug-X"]
    dup = config()
    dup["ingredients"]["drugx"]["synonyms"] = ["ypsilon"]
    for n, bad in enumerate((no_product, extra, wrong_name, not_normalized, dup)):
        root = make_root(tmp_path / str(n), bad)
        assert run(root, "fetch", transport=fda_transport(STANDARD)) == 3
        assert run(root, "build", "--version", "1.0.0") == 3


def test_class_basis_must_be_in_the_label(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    cfg = config()
    cfg["classes"]["widget blockers"]["members"]["drugy"]["basis"] = "invented by memory"
    (root / "data/interactions/config.json").write_text(json.dumps(cfg))
    assert run(root, "build", "--version", "1.0.0") == 3


def test_stopped_request_is_out_of_scope(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    cfg, per_patient = bit.validate_config(
        json.loads((root / "data/interactions/config.json").read_text(encoding="utf-8")),
        root / "data" / "bundles",
    )
    assert bit.in_scope_pairs(cfg, per_patient) == {("drugx", "drugy"): 1}


def test_co_formulated_ingredients_are_not_a_pair() -> None:
    cfg = {"products": {"1": {"ingredients": ["a", "b"]}, "2": {"ingredients": ["c"]}}}
    one_request = {"p": [("r1", "1")]}
    assert bit.in_scope_pairs(cfg, one_request) == {}
    two = {"p": [("r1", "1"), ("r2", "2")], "q": [("r3", "1"), ("r4", "2")]}
    assert bit.in_scope_pairs(cfg, two) == {("a", "c"): 2, ("b", "c"): 2}


# ------------------------------------------------------------------ build, review, check


def test_build_without_review_writes_candidates_and_exits_6(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    assert run(root, "build", "--version", "1.0.0") == 6
    data = candidates(root)
    assert list(data) == ["built_from", "pairs", "no_label", "groups"]
    assert data["pairs"] == [{"ingredients": ["drugx", "drugy"], "patients": 1}]
    assert [(g["ingredient"], g["partner"]) for g in data["groups"]] == [("drugx", "drugy")]
    group = data["groups"][0]
    assert group["id"] == bit.group_id(SET_X, "drugx", "drugy")
    texts = [c["text"] for c in group["candidates"]]
    assert texts == ["Do not take with Drugy."]
    assert [c["text"] for c in group["candidates"][0]["context"]] == [
        "Intro sentence.",
        "Another sentence.",
    ]
    assert not (root / "src/fhir_agent/interactions/table.json").exists()


def test_build_entry_and_source_construction(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    run(root, "build", "--version", "1.0.0")
    group = candidates(root)["groups"][0]
    cand = group["candidates"][0]
    after = cand["context"][-1]["id"]
    write_review(
        root,
        {
            group["id"]: {
                "decision": "accept",
                "sentences": [cand["id"], after],
                "reviewed_on": "2026-12-03",
                "note": "ok",
            }
        },
    )
    assert run(root, "build", "--version", "1.0.0") == 0
    table = json.loads(
        (root / "src/fhir_agent/interactions/table.json").read_text(encoding="utf-8")
    )
    assert list(table) == ["table_version", "sources", "ingredients", "entries"]
    (entry,) = table["entries"]
    assert entry["drug_a"] == {"label": "Drugxex (drugx)", "ingredients": ["drugx"]}
    assert entry["drug_b"] == {"label": "Drugy", "ingredients": ["drugy"]}
    # label order: the context sentence precedes the candidate, joined with an ellipsis
    assert entry["interaction"] == "Another sentence. " + chr(0x2026) + " Do not take with Drugy."
    assert entry["severity"] == "label section: Warnings"
    assert entry["source"] == f"openfda-{SET_X}" and entry["source_location"] == "Warnings"
    assert entry["added_in"] == "1.0.0"
    source = table["sources"][f"openfda-{SET_X}"]
    assert source["set_id"] == SET_X and source["spl_version"] == "3"
    assert source["effective_time"] == "20250101" and source["accessed"] == "2026-12-03"
    assert source["citation"] == (
        f"Drugxex (drugx), Acme. SPL set ID {SET_X}, version 3, effective 2025-01-01. "
        "openFDA drug label API, data updated 2026-12-03."
    )
    assert source["licence"].startswith("CC0 1.0")
    assert table["ingredients"]["drugy"] == {"rxnorm_codes": ["222"], "synonyms": ["ypsilon"]}
    # a stopped product (333) is not in the config: only configured ingredients appear
    assert set(table["ingredients"]) == {"drugx", "drugy"}


def test_build_is_deterministic_and_check_passes(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    run(root, "build", "--version", "1.0.0")
    accept_all(root)
    assert run(root, "build", "--version", "1.0.0") == 0
    first = (root / "src/fhir_agent/interactions/table.json").read_bytes()
    first_c = (root / "data/interactions/candidates.json").read_bytes()
    assert run(root, "build", "--version", "1.0.0") == 0
    assert (root / "src/fhir_agent/interactions/table.json").read_bytes() == first
    assert (root / "data/interactions/candidates.json").read_bytes() == first_c
    assert run(root, "build", "--check") == 0
    assert run(root, "build", "--check", "--version", "1.0.0") == 2


def test_check_fails_when_a_file_differs(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    run(root, "build", "--version", "1.0.0")
    accept_all(root)
    run(root, "build", "--version", "1.0.0")
    table = root / "src/fhir_agent/interactions/table.json"
    original = table.read_bytes()
    table.write_bytes(original.replace(b"Drugy", b"Drugz", 1))
    assert run(root, "build", "--check") == 7
    table.write_bytes(original)
    snapshot = root / f"data/interactions/labels/{SET_X}.json"
    snapshot.write_bytes(snapshot.read_bytes().replace(b"raises", b"lifts"))
    assert run(root, "build", "--check") == 7


def test_review_problems_exit_6(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    run(root, "build", "--version", "1.0.0")
    group = candidates(root)["groups"][0]
    cand = group["candidates"][0]["id"]
    ok = {"sentences": [cand], "reviewed_on": "2026-12-03", "note": ""}
    cases: list[dict[str, Any]] = [
        {},  # missing decision
        {group["id"]: {**ok, "decision": "accept"}, "ix-stale": {**ok, "decision": "reject"}},
        {group["id"]: {**ok, "decision": "reject"}},  # rejected with sentences
        {group["id"]: {**ok, "decision": "accept", "sentences": []}},
        {group["id"]: {**ok, "decision": "accept", "sentences": ["s-unknown"]}},
        {group["id"]: {**ok, "decision": "maybe"}},
        {group["id"]: {"decision": "reject", "sentences": []}},
    ]
    for decisions in cases:
        write_review(root, decisions)
        assert run(root, "build", "--version", "1.0.0") == 6, decisions
    write_review(root, {group["id"]: {**ok, "decision": "accept"}})
    assert run(root, "build", "--version", "1.0.0") == 0


def test_rejecting_every_group_gives_a_table_without_entries(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    run(root, "build", "--version", "1.0.0")
    group = candidates(root)["groups"][0]
    write_review(
        root,
        {
            group["id"]: {
                "decision": "reject",
                "sentences": [],
                "reviewed_on": "2026-12-03",
                "note": "",
            }
        },
    )
    assert run(root, "build", "--version", "2.0.0") == 0
    table = json.loads(
        (root / "src/fhir_agent/interactions/table.json").read_text(encoding="utf-8")
    )
    assert table["entries"] == [] and table["sources"] == {}


def test_usage_errors_exit_2(tmp_path: Path) -> None:
    root = fetched_root(tmp_path)
    assert run(root) == 2
    assert run(root, "nonsense") == 2
    run(root, "build", "--version", "1.0.0")
    accept_all(root)
    assert run(root, "build") == 2
    assert run(root, "build", "--version", "1.0") == 2


def test_missing_snapshot_exits_3(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    assert run(root, "build", "--version", "1.0.0") == 3
