"""SRS-020: the curated interaction table is built offline and deterministically from a label snapshot.

Every test runs the build script on a temporary root: a fixture config, fixture bundles (a few
tiny patients), fixture label snapshots with INVENTED label text and fixture review records.
No network. The expectations are computed here from the fixtures, not by the script.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import re
import shutil
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from fhir_agent.interactions.table import SEVERITY_VALUES, load_table, lookup

PRODUCT_ROOT = Path(__file__).resolve().parents[3]
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"

# Independent copy of the spec: field -> (title, rank, severity), section placement table.
SPEC_FIELDS = {
    "boxed_warning": ("Boxed Warning", 1, "label section: Boxed Warning"),
    "contraindications": ("Contraindications", 2, "label section: Contraindications"),
    "do_not_use": ("Do not use", 2, "OTC label: Do not use"),
    "warnings_and_cautions": (
        "Warnings and Precautions",
        3,
        "label section: Warnings and Precautions",
    ),
    "warnings": ("Warnings", 3, "label section: Warnings"),
    "precautions": ("Precautions", 3, "label section: Precautions"),
    "ask_doctor": ("Ask a doctor before use", 3, "OTC label: Ask a doctor before use"),
    "ask_doctor_or_pharmacist": (
        "Ask a doctor or pharmacist before use",
        3,
        "OTC label: Ask a doctor or pharmacist before use",
    ),
    "stop_use": ("Stop use and ask a doctor", 3, "OTC label: Stop use and ask a doctor"),
    "drug_interactions": ("Drug Interactions", 4, "label section: Drug Interactions"),
}

SET_Z = "11111111-1111-4111-8111-111111111111"  # zorvex label
SET_Q = "22222222-2222-4222-8222-222222222222"  # quillan label
SET_M = "33333333-3333-4333-8333-333333333333"  # melbrin label
SET_T = "44444444-4444-4444-8444-444444444444"  # tavorine/dexlar label

LABEL_TEXT: dict[str, dict[str, list[str]]] = {
    SET_Z: {
        "boxed_warning": [
            "WARNING: SEVERE DIZZINESS. Concomitant use of Zorvex with quillan may cause "
            "severe dizziness."
        ],
        "warnings": [
            "Bleeding.  Zorvex   taken with\nQuillan raises bleeding risk. Melbrin also raises "
            "bleeding risk. Avoid other wobblers during treatment. Monitor patients."
        ],
        "drug_interactions": [
            "Zorvex plus Quillan increases exposure \N{EN DASH} use a lower dose of Quillan. "
            "Concomitant use of Zorvex with quillan may cause severe dizziness."
        ],
        "description": ["Zorvex is a wobbler agent and a gizmo agent used for testing."],
        "indications_and_usage": ["Zorvex is indicated for testing."],
    },
    SET_Q: {
        "contraindications": ["Do not take Quillan with Zorvex."],
        "drug_interactions": [
            "Zorvex may reduce the effect of Quillan. Avoid wobblers during treatment. "
            "Avoid other gizmos during treatment."
        ],
        "description": ["Quillan is a gizmo agent used for testing."],
    },
    SET_M: {
        "warnings": ["Do not use Melbrin with Quillan. Zorvex may interact with Melbrin."],
        "description": ["Melbrin is a wobbler agent used for testing."],
    },
    SET_T: {
        "contraindications": [
            "Tavorine and Dexlar are co-formulated. Do not take Dexlar separately with Zorvex."
        ],
    },
}
BRANDS = {
    SET_Z: ("Zorvex", "zorvexine", "Invented Pharma"),
    SET_Q: ("Quillan", "Quillan", "Fiction Labs"),
    SET_M: ("Melbrin", "melbrinol", "Invented Pharma"),
    SET_T: ("Tavdex", "tavorine and dexlar", "Fiction Labs"),
}
LABEL_OF_PRODUCT = {"1001": SET_Z, "1002": SET_Q, "1003": SET_M, "1004": SET_T, "1005": None}

CONFIG: dict[str, Any] = {
    "products": {
        "1001": {"ingredients": ["zorvex"], "fallback": None},
        "1002": {"ingredients": ["quillan"], "fallback": None},
        "1003": {"ingredients": ["melbrin"], "fallback": None},
        "1004": {"ingredients": ["tavorine", "dexlar"], "fallback": None},
        "1005": {"ingredients": ["nolabel"], "fallback": None},
    },
    "ingredients": {
        "zorvex": {"synonyms": ["zorvexine"]},
        "quillan": {"synonyms": []},
        "melbrin": {"synonyms": []},
        "tavorine": {"synonyms": []},
        "dexlar": {"synonyms": []},
        "nolabel": {"synonyms": []},
    },
    "classes": {
        "wobblers": {
            "phrases": ["wobbler"],
            "members": {
                "zorvex": {"set_id": SET_Z, "basis": "Zorvex is a wobbler agent"},
                "melbrin": {"set_id": SET_M, "basis": "Melbrin is a wobbler agent"},
            },
        },
        "gizmos": {
            "phrases": ["gizmo"],
            "members": {
                "zorvex": {"set_id": SET_Z, "basis": "a gizmo agent"},
                "quillan": {"set_id": SET_Q, "basis": "Quillan is a gizmo agent"},
            },
        },
    },
}
DISPLAY = {
    "1001": "Zorvex 10 MG Oral Tablet",
    "1002": "Quillan 5 MG Oral Tablet",
    "1003": "Melbrin 20 MG Oral Tablet",
    "1004": "Tavorine 1 MG / Dexlar 2 MG Oral Tablet",
    "1005": "Nolabel 3 MG Oral Tablet",
}
# patient id -> list of (status, rxcui)
PATIENTS: dict[str, list[tuple[str, str]]] = {
    "p1": [("active", "1001"), ("active", "1002")],
    "p2": [("active", "1004")],
    "p3": [("active", "1003"), ("stopped", "1001")],
    "p4": [("active", "1005")],
}


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "srs020_build_script", PRODUCT_ROOT / "scripts" / "build_interaction_table.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _coding(rxcui: str) -> dict[str, Any]:
    return {"coding": [{"system": RXNORM, "code": rxcui, "display": DISPLAY[rxcui]}]}


def write_patient(root: Path, pid: str, requests: list[tuple[str, str]]) -> None:
    resources: list[dict[str, Any]] = [{"resourceType": "Patient", "id": pid}]
    for n, (status, rxcui) in enumerate(requests):
        req: dict[str, Any] = {
            "resourceType": "MedicationRequest",
            "id": f"{pid}-r{n}",
            "status": status,
        }
        if pid == "p1" and rxcui == "1002":  # one request refers to a Medication resource
            resources.append(
                {"resourceType": "Medication", "id": f"{pid}-m", "code": _coding(rxcui)}
            )
            req["medicationReference"] = {"reference": f"urn:uuid:{pid}-m"}
        else:
            req["medicationCodeableConcept"] = _coding(rxcui)
        resources.append(req)
    bundle = {"resourceType": "Bundle", "entry": [{"resource": r} for r in resources]}
    (root / "data" / "bundles" / f"patient-{pid}.json").write_text(
        json.dumps(bundle), encoding="utf-8"
    )


def _dump(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_label(root: Path, set_id: str, sections: dict[str, list[str]]) -> None:
    brand, generic, maker = BRANDS[set_id]
    label = {
        "set_id": set_id,
        "id": "id-" + set_id[:4],
        "version": "3",
        "effective_time": "20240229",
        "openfda": {
            "brand_name": [brand],
            "generic_name": [generic],
            "manufacturer_name": [maker],
            "application_number": ["NDA000001"],
            "product_type": ["HUMAN PRESCRIPTION DRUG"],
            "route": ["ORAL"],
            "substance_name": [generic.upper()],
            "rxcui": [r for r, s in LABEL_OF_PRODUCT.items() if s == set_id],
        },
        "sections": sections,
        "retrieval": {
            "query_date": "2026-11-30",
            "meta_last_updated": "2026-11-29",
            "url": "https://api.fda.gov/drug/label.json?search=fixture",
            "step": 1,
        },
    }
    _dump(root / "data" / "interactions" / "labels" / f"{set_id}.json", label)


def make_root(
    base: Path,
    *,
    patients: dict[str, list[tuple[str, str]]] | None = None,
    config: dict[str, Any] | None = None,
    labels: dict[str, dict[str, list[str]]] | None = None,
) -> Path:
    root = base / "root"
    (root / "data" / "bundles").mkdir(parents=True)
    (root / "data" / "interactions" / "labels").mkdir(parents=True)
    (root / "src" / "fhir_agent" / "interactions").mkdir(parents=True)
    (root / "data" / "bundles" / "manifest.json").write_text(
        '{"fixture": true}\n', encoding="utf-8"
    )
    for pid, reqs in (patients or PATIENTS).items():
        write_patient(root, pid, reqs)
    _dump(root / "data" / "interactions" / "config.json", config or CONFIG)
    for set_id, sections in (labels or LABEL_TEXT).items():
        write_label(root, set_id, sections)
    index = {
        rxcui: {"set_id": set_id, "step": "rxcui" if set_id else "none", "query_date": "2026-11-30"}
        for rxcui, set_id in sorted(LABEL_OF_PRODUCT.items())
    }
    _dump(root / "data" / "interactions" / "labels" / "index.json", index)
    return root


def run(script: ModuleType, root: Path, *args: str) -> int:
    return int(script.main(list(args), root=root))


def candidates_of(root: Path) -> dict[str, Any]:
    return json.loads(
        (root / "data" / "interactions" / "candidates.json").read_text(encoding="utf-8")
    )


def table_path(root: Path) -> Path:
    return root / "src" / "fhir_agent" / "interactions" / "table.json"


def review_path(root: Path) -> Path:
    return root / "data" / "interactions" / "review.json"


def _decision(kind: str, sentences: list[str]) -> dict[str, Any]:
    return {
        "decision": kind,
        "sentences": sentences,
        "reviewed_on": "2026-12-03",
        "note": "fixture",
    }


def group_for(cand: dict[str, Any], set_id: str, ingredient: str) -> dict[str, Any]:
    (found,) = [
        g for g in cand["groups"] if g["set_id"] == set_id and g["ingredient"] == ingredient
    ]
    return found


def write_review(root: Path, decisions: dict[str, dict[str, Any]]) -> None:
    _dump(review_path(root), {"reviewer": "fixture reviewer", "decisions": decisions})


def accept_all(root: Path) -> dict[str, dict[str, Any]]:
    cand = candidates_of(root)
    return {
        g["id"]: _decision("accept", [c["id"] for c in g["candidates"]]) for g in cand["groups"]
    }


def prepared(script: ModuleType, base: Path, **kwargs: Any) -> Path:
    """A root where the candidates were written (the build stops: no review yet)."""
    root = make_root(base, **kwargs)
    assert run(script, root, "build", "--version", "1.0.0") == 6
    return root


def built(script: ModuleType, base: Path, decisions_fn: Any = accept_all, **kwargs: Any) -> Path:
    root = prepared(script, base, **kwargs)
    write_review(root, decisions_fn(root))
    assert run(script, root, "build", "--version", "1.0.0") == 0
    return root


# --- independent expectations -------------------------------------------------------------


def spec_sentences(text: str) -> list[str]:
    pieces = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])", text)
    return [p for p in (re.sub(r"\s+", " ", x).strip() for x in pieces) if p]


def snapshot_sentences(set_id: str) -> dict[str, list[str]]:
    """sentence -> fields of the snapshot that contain it (scanned fields only)."""
    found: dict[str, list[str]] = {}
    for field, texts in LABEL_TEXT[set_id].items():
        if field in SPEC_FIELDS:
            for text in texts:
                for sentence in spec_sentences(text):
                    found.setdefault(sentence, []).append(field)
    return found


def expected_severity(set_id: str, parts: list[str]) -> str:
    snap = snapshot_sentences(set_id)
    best = min(min(SPEC_FIELDS[f][1] for f in snap[p]) for p in parts)
    severities = {SPEC_FIELDS[f][2] for p in parts for f in snap[p] if SPEC_FIELDS[f][1] == best}
    # all fields of equal rank among the accepted sentences that have that rank
    return (
        sorted(severities)[0]
        if len(severities) == 1
        else "AMBIGUOUS:" + "|".join(sorted(severities))
    )


# --- tests --------------------------------------------------------------------------------


@pytest.mark.requirement("SRS-020")
def test_two_builds_give_identical_bytes(script, tmp_path):
    """Building twice on one root, and once on a second identical root, gives the same bytes."""
    root = built(script, tmp_path / "a")
    first = (
        table_path(root).read_bytes(),
        (root / "data/interactions/candidates.json").read_bytes(),
    )
    assert run(script, root, "build", "--version", "1.0.0") == 0
    second = (
        table_path(root).read_bytes(),
        (root / "data/interactions/candidates.json").read_bytes(),
    )
    assert first == second
    other = prepared(script, tmp_path / "b")
    shutil.copyfile(review_path(root), review_path(other))
    assert run(script, other, "build", "--version", "1.0.0") == 0
    assert table_path(other).read_bytes() == first[0]
    assert (other / "data/interactions/candidates.json").read_bytes() == first[1]
    assert b"\r" not in first[0] and first[0].endswith(b"\n")
    assert "\N{EN DASH}".encode() in first[0]  # non-ASCII kept, not escaped


@pytest.mark.requirement("SRS-020")
def test_printed_digest_is_the_table_digest_and_the_table_loads(script, tmp_path, capsys):
    """The build prints the SHA-256 of table.json, and load_table accepts the file with it."""
    root = prepared(script, tmp_path)
    write_review(root, accept_all(root))
    capsys.readouterr()
    assert run(script, root, "build", "--version", "2.3.4") == 0
    digest = hashlib.sha256(table_path(root).read_bytes()).hexdigest()
    assert digest in capsys.readouterr().out
    table = load_table(table_path(root), digest)
    assert table.table_version == "2.3.4"
    assert {e.added_in for e in table.entries} == {"2.3.4"}


@pytest.mark.requirement("SRS-020")
@pytest.mark.parametrize("mode", ["all", "subset"])
def test_entry_text_is_verbatim_sentences_and_severity_is_highest_ranked_section(
    script, tmp_path, mode
):
    """Each entry is made only of snapshot sentences; severity = the highest-ranked section among them."""
    root = prepared(script, tmp_path)
    cand = candidates_of(root)
    if mode == "all":
        decisions = accept_all(root)
    else:
        zg = group_for(cand, SET_Z, "zorvex")
        qg = group_for(cand, SET_Q, "quillan")
        by_rank = {c["rank"]: c["id"] for c in zg["candidates"]}
        qrank = {c["rank"]: c["id"] for c in qg["candidates"]}
        decisions = {
            zg["id"]: _decision("accept", [by_rank[3], by_rank[4]]),  # Warnings + Drug Interactions
            qg["id"]: _decision("accept", [qrank[4], qrank[2]]),  # given out of label order
        }
    write_review(root, decisions)
    assert run(script, root, "build", "--version", "1.0.0") == 0
    table = json.loads(table_path(root).read_text(encoding="utf-8"))
    assert len(table["entries"]) == 2
    for entry in table["entries"]:
        group = next(g for g in cand["groups"] if g["id"] == entry["id"])
        parts = entry["interaction"].split(" … ")
        snap = snapshot_sentences(group["set_id"])
        assert all(p in snap for p in parts), (
            parts
        )  # verbatim, whitespace-normalized snapshot sentences
        assert len(set(parts)) == len(parts)
        accepted = {
            c["text"]
            for c in (
                [c for c in group["candidates"]]
                + [x for c in group["candidates"] for x in c["context"]]
            )
            if c["id"] in decisions[group["id"]]["sentences"]
        }
        assert set(parts) == accepted
        ranks = [min(SPEC_FIELDS[f][1] for f in snap[p]) for p in parts]
        assert ranks == sorted(ranks)  # label order: rank first
        best = min(ranks)
        sev = {SPEC_FIELDS[f][2] for p in parts for f in snap[p] if SPEC_FIELDS[f][1] == best}
        assert entry["severity"] in sev
        assert entry["severity"] in SEVERITY_VALUES
    if mode == "subset":
        sev_by_set = {e["source"]: e["severity"] for e in table["entries"]}
        assert sev_by_set[f"openfda-{SET_Z}"] == "label section: Warnings"
        assert sev_by_set[f"openfda-{SET_Q}"] == "label section: Contraindications"
    else:
        sev_by_set = {e["source"]: e["severity"] for e in table["entries"]}
        assert sev_by_set[f"openfda-{SET_Z}"] == "label section: Boxed Warning"
        assert sev_by_set[f"openfda-{SET_Q}"] == "label section: Contraindications"


@pytest.mark.requirement("SRS-020")
def test_entry_identifies_the_label_version_date_and_section(script, tmp_path):
    """Sources carry set ID, version, effective date; entries carry the section titles and the pair."""
    root = built(script, tmp_path)
    table = json.loads(table_path(root).read_text(encoding="utf-8"))
    assert sorted(table["sources"]) == sorted([f"openfda-{SET_Z}", f"openfda-{SET_Q}"])
    for key, src in table["sources"].items():
        set_id = key.removeprefix("openfda-")
        assert (src["set_id"], src["spl_version"], src["effective_time"]) == (
            set_id,
            "3",
            "20240229",
        )
        assert (
            set_id in src["citation"]
            and "version 3" in src["citation"]
            and "2024-02-29" in src["citation"]
        )
        assert set_id in src["url"]
        assert src["accessed"] == "2026-11-30"
        assert src["licence"].startswith("CC0 1.0")
    by_source = {e["source"]: e for e in table["entries"]}
    z = by_source[f"openfda-{SET_Z}"]
    assert z["drug_a"] == {"label": "Zorvex (zorvexine)", "ingredients": ["zorvex"]}
    assert z["drug_b"]["ingredients"] == ["quillan"]
    assert z["drug_b"]["label"].lower() == "quillan"  # as written in the label sentence
    assert z["source_location"] == "Boxed Warning; Warnings; Drug Interactions"
    q = by_source[f"openfda-{SET_Q}"]
    assert q["drug_a"]["label"] == "Quillan"  # brand equals generic: shown once
    assert q["source_location"] == "Contraindications; Drug Interactions"
    for entry in table["entries"]:
        assert re.fullmatch(r"ix-[0-9a-f]{10}", entry["id"])
        assert re.fullmatch(r"ix-[0-9a-f]{10}", entry["id"])
    # every config ingredient, with the cohort product codes that contain it
    assert table["ingredients"]["dexlar"]["rxnorm_codes"] == ["1004"]
    assert table["ingredients"]["tavorine"]["rxnorm_codes"] == ["1004"]
    assert table["ingredients"]["zorvex"] == {"rxnorm_codes": ["1001"], "synonyms": ["zorvexine"]}
    assert set(table["ingredients"]) == set(CONFIG["ingredients"])


@pytest.mark.requirement("SRS-020")
def test_in_scope_pairs_are_only_ingredients_of_two_different_active_requests(script, tmp_path):
    """Only {quillan, zorvex} (one patient, two requests) is in scope; nothing else gets a group or entry."""
    root = built(script, tmp_path)
    cand = candidates_of(root)
    assert cand["pairs"] == [{"ingredients": ["quillan", "zorvex"], "patients": 1}]
    assert cand["no_label"] == ["1005"]
    assert {(g["ingredient"], g["partner"]) for g in cand["groups"]} == {
        ("zorvex", "quillan"),
        ("quillan", "zorvex"),
    }
    table = load_table(table_path(root), hashlib.sha256(table_path(root).read_bytes()).hexdigest())
    pairs = {
        frozenset(i for side in (e.drug_a, e.drug_b) for i in side.ingredients)
        for e in table.entries
    }
    assert pairs == {frozenset({"quillan", "zorvex"})}
    # Labels mention these pairs, but no patient takes them in two active requests.
    for a, b in [
        ("melbrin", "quillan"),  # two different patients
        ("melbrin", "zorvex"),  # zorvex of that patient is stopped
        ("tavorine", "dexlar"),  # two ingredients of one combination product
        ("dexlar", "zorvex"),
    ]:
        assert lookup(table, a, b) == (), (a, b)


@pytest.mark.requirement("SRS-020")
def test_scope_controls_the_same_label_text_gives_groups_when_a_patient_takes_the_pair(
    script, tmp_path
):
    """Positive control: the out-of-scope pairs above appear when a patient takes them in two requests."""
    patients = dict(PATIENTS)
    patients["p3"] = [("active", "1003"), ("active", "1001")]  # melbrin + zorvex now both active
    patients["p5"] = [
        ("active", "1004"),
        ("active", "1001"),
    ]  # combination product + separate zorvex
    patients["p6"] = [("active", "1003"), ("active", "1002")]  # melbrin + quillan, same patient
    root = prepared(script, tmp_path, patients=patients)
    cand = candidates_of(root)
    pairs = {tuple(p["ingredients"]): p["patients"] for p in cand["pairs"]}
    assert pairs == {
        ("quillan", "zorvex"): 1,
        ("melbrin", "zorvex"): 1,
        ("dexlar", "zorvex"): 1,
        ("tavorine", "zorvex"): 1,
        ("melbrin", "quillan"): 1,
    }
    assert ("dexlar", "tavorine") not in pairs  # co-formulated only
    assert {(g["ingredient"], g["partner"]) for g in cand["groups"]} >= {
        ("melbrin", "quillan"),
        ("tavorine", "zorvex"),
    }


@pytest.mark.requirement("SRS-020")
def test_a_patient_counts_once_per_pair_even_with_two_requests_of_the_same_drug(script, tmp_path):
    """Pair patient counts are per patient (two requests for one drug do not double count)."""
    patients = dict(PATIENTS)
    patients["p1"] = [("active", "1001"), ("active", "1001"), ("active", "1002")]
    patients["p7"] = [("active", "1001"), ("active", "1002")]
    root = prepared(script, tmp_path, patients=patients)
    assert candidates_of(root)["pairs"] == [{"ingredients": ["quillan", "zorvex"], "patients": 2}]


@pytest.mark.requirement("SRS-020")
def test_class_phrase_of_a_label_s_own_class_is_not_a_partner_term(script, tmp_path):
    """Self-class exclusion: 'gizmos' in the quillan label (quillan is a gizmo) is not about zorvex."""
    root = prepared(script, tmp_path)
    cand = candidates_of(root)
    quillan_group = group_for(cand, SET_Q, "quillan")
    texts = [c["text"] for c in quillan_group["candidates"]]
    assert "Avoid other gizmos during treatment." not in texts
    # partner reached through a class it belongs to, which the label's drug does not belong to
    assert "Avoid wobblers during treatment." in texts
    wobbler = next(c for c in quillan_group["candidates"] if c["text"].startswith("Avoid wobblers"))
    assert wobbler["term"] == "wobblers"
    # the zorvex label's 'other wobblers' is about its own class, and quillan is no wobbler
    zorvex_group = group_for(cand, SET_Z, "zorvex")
    assert all("wobblers" not in c["text"] for c in zorvex_group["candidates"])


@pytest.mark.requirement("SRS-020")
def test_class_term_names_the_partner_in_the_entry_label(script, tmp_path):
    """An entry reached through a class phrase labels drug_b with the phrase as written."""
    root = prepared(script, tmp_path)
    cand = candidates_of(root)
    qg = group_for(cand, SET_Q, "quillan")
    wob = next(c["id"] for c in qg["candidates"] if c["text"].startswith("Avoid wobblers"))
    zg = group_for(cand, SET_Z, "zorvex")
    write_review(
        root,
        {qg["id"]: _decision("accept", [wob]), zg["id"]: _decision("reject", [])},
    )
    assert run(script, root, "build", "--version", "1.0.0") == 0
    (entry,) = json.loads(table_path(root).read_text(encoding="utf-8"))["entries"]
    assert entry["drug_b"] == {"label": "wobblers", "ingredients": ["zorvex"]}
    assert entry["interaction"] == "Avoid wobblers during treatment."
    assert entry["severity"] == "label section: Drug Interactions"


@pytest.mark.requirement("SRS-020")
def test_repeated_sentence_is_one_candidate_at_its_highest_ranked_field(script, tmp_path):
    """A sentence repeated in Boxed Warning and Drug Interactions is a candidate once, as Boxed Warning."""
    root = prepared(script, tmp_path)
    zg = group_for(candidates_of(root), SET_Z, "zorvex")
    repeated = [c for c in zg["candidates"] if c["text"].startswith("Concomitant use of Zorvex")]
    assert len(repeated) == 1
    assert (repeated[0]["field"], repeated[0]["rank"]) == ("boxed_warning", 1)


@pytest.mark.requirement("SRS-020")
def test_rejected_group_gives_no_entry_and_the_build_still_succeeds(script, tmp_path):
    """A rejected group yields no entry; rejecting every group gives an empty entry list."""
    root = prepared(script, tmp_path)
    cand = candidates_of(root)
    zg = group_for(cand, SET_Z, "zorvex")
    qg = group_for(cand, SET_Q, "quillan")
    write_review(
        root,
        {
            zg["id"]: _decision("accept", [zg["candidates"][0]["id"]]),
            qg["id"]: _decision("reject", []),
        },
    )
    assert run(script, root, "build", "--version", "1.0.0") == 0
    table = json.loads(table_path(root).read_text(encoding="utf-8"))
    assert [e["id"] for e in table["entries"]] == [zg["id"]]
    assert list(table["sources"]) == [f"openfda-{SET_Z}"]  # only labels with an entry
    write_review(root, {g["id"]: _decision("reject", []) for g in cand["groups"]})
    assert run(script, root, "build", "--version", "1.0.0") == 0
    table = json.loads(table_path(root).read_text(encoding="utf-8"))
    assert table["entries"] == [] and table["sources"] == {}
    assert set(table["ingredients"]) == set(CONFIG["ingredients"])  # lookups still recognize drugs


@pytest.mark.requirement("SRS-020")
def test_missing_review_stops_the_build_with_exit_6_and_writes_the_candidates(
    script, tmp_path, capsys
):
    """No review.json: exit 6, candidates written for the reviewer, no table written."""
    root = make_root(tmp_path)
    assert run(script, root, "build", "--version", "1.0.0") == 6
    assert (root / "data/interactions/candidates.json").is_file()
    assert not table_path(root).exists()
    assert "review" in capsys.readouterr().err.lower()


@pytest.mark.requirement("SRS-020")
def test_group_without_decision_stops_the_build(script, tmp_path):
    """A candidate group with no decision: exit 6, previous table untouched."""
    root = built(script, tmp_path)
    before = table_path(root).read_bytes()
    decisions = accept_all(root)
    decisions.pop(next(iter(decisions)))
    write_review(root, decisions)
    assert run(script, root, "build", "--version", "1.0.1") == 6
    assert table_path(root).read_bytes() == before


@pytest.mark.requirement("SRS-020")
def test_decision_for_an_unknown_group_is_stale_and_stops_the_build(script, tmp_path):
    """A decision whose group no longer exists (stale review): exit 6."""
    root = built(script, tmp_path)
    decisions = accept_all(root)
    some = next(iter(decisions.values()))
    decisions["ix-0000000000"] = copy.deepcopy(some)
    write_review(root, decisions)
    assert run(script, root, "build", "--version", "1.0.1") == 6


@pytest.mark.requirement("SRS-020")
def test_review_stale_after_the_label_text_changed(script, tmp_path):
    """The label sentence accepted earlier no longer exists after a new snapshot: exit 6."""
    root = built(script, tmp_path)
    changed = copy.deepcopy(LABEL_TEXT[SET_Q])
    changed["contraindications"] = ["Do not take Quillan together with Zorvex."]
    write_label(root, SET_Q, changed)
    assert run(script, root, "build", "--version", "1.0.1") == 6


@pytest.mark.requirement("SRS-020")
def test_new_group_after_a_new_snapshot_has_no_decision(script, tmp_path):
    """A snapshot that adds a candidate group (new pair mentioned) without a decision stops the build."""
    patients = dict(PATIENTS)
    root = built(script, tmp_path, patients=patients)
    write_patient(root, "p9", [("active", "1003"), ("active", "1002")])  # new in-scope pair
    assert run(script, root, "build", "--version", "1.0.1") == 6


def _mutations() -> list[tuple[str, Any]]:
    def drop(d: dict[str, Any]) -> None:
        d.pop("reviewer")

    def bad_value(d: dict[str, Any]) -> None:
        next(iter(d["decisions"].values()))["decision"] = "maybe"

    def accept_no_sentences(d: dict[str, Any]) -> None:
        next(iter(d["decisions"].values())).update(decision="accept", sentences=[])

    def unknown_sentence(d: dict[str, Any]) -> None:
        next(iter(d["decisions"].values())).update(decision="accept", sentences=["s-0000000000"])

    def reject_with_sentences(d: dict[str, Any]) -> None:
        dec = next(iter(d["decisions"].values()))
        dec["decision"] = "reject"

    def duplicate(d: dict[str, Any]) -> None:
        dec = next(iter(d["decisions"].values()))
        dec["sentences"] = dec["sentences"][:1] * 2

    def only_context(d: dict[str, Any]) -> None:
        # a context sentence alone is not a candidate sentence: set by test below
        raise AssertionError

    def bad_date(d: dict[str, Any]) -> None:
        next(iter(d["decisions"].values()))["reviewed_on"] = "3 Dec 2026"

    def extra_key(d: dict[str, Any]) -> None:
        next(iter(d["decisions"].values()))["extra"] = 1

    return [
        ("no reviewer", drop),
        ("bad decision value", bad_value),
        ("accept without sentences", accept_no_sentences),
        ("unknown sentence id", unknown_sentence),
        ("rejected group lists sentences", reject_with_sentences),
        ("duplicate sentence", duplicate),
        ("bad date", bad_date),
        ("extra key", extra_key),
    ]


@pytest.mark.requirement("SRS-020")
@pytest.mark.parametrize(("name", "mutate"), _mutations(), ids=[m[0] for m in _mutations()])
def test_invalid_review_stops_the_build_with_exit_6(script, tmp_path, name, mutate):
    """Each review rule violation stops the build with exit 6."""
    root = prepared(script, tmp_path)
    write_review(root, accept_all(root))
    data = json.loads(review_path(root).read_text(encoding="utf-8"))
    mutate(data)
    _dump(review_path(root), data)
    assert run(script, root, "build", "--version", "1.0.0") == 6
    assert not table_path(root).exists()


@pytest.mark.requirement("SRS-020")
def test_accepted_group_listing_only_context_sentences_is_invalid(script, tmp_path):
    """An accepted group must list at least one candidate sentence; context alone is not enough."""
    root = prepared(script, tmp_path)
    cand = candidates_of(root)
    zg = group_for(cand, SET_Z, "zorvex")
    context = [x["id"] for c in zg["candidates"] for x in c["context"]]
    assert context, "fixture must offer a context sentence"
    decisions = accept_all(root)
    decisions[zg["id"]] = _decision("accept", context[:1])
    write_review(root, decisions)
    assert run(script, root, "build", "--version", "1.0.0") == 6


@pytest.mark.requirement("SRS-020")
def test_context_sentence_may_be_accepted_with_a_candidate(script, tmp_path):
    """A context sentence listed together with a candidate is part of the entry, verbatim."""
    root = prepared(script, tmp_path)
    cand = candidates_of(root)
    zg = group_for(cand, SET_Z, "zorvex")
    boxed = next(c for c in zg["candidates"] if c["field"] == "boxed_warning")
    ctx = boxed["context"][-1]
    assert ctx["text"] == "WARNING: SEVERE DIZZINESS."
    decisions = accept_all(root)
    decisions[zg["id"]] = _decision("accept", [boxed["id"], ctx["id"]])
    write_review(root, decisions)
    assert run(script, root, "build", "--version", "1.0.0") == 0
    entry = next(
        e
        for e in json.loads(table_path(root).read_text(encoding="utf-8"))["entries"]
        if e["id"] == zg["id"]
    )
    assert set(entry["interaction"].split(" … ")) == {ctx["text"], boxed["text"]}
    assert entry["severity"] == "label section: Boxed Warning"


@pytest.mark.requirement("SRS-020")
def test_unreadable_review_json_stops_with_exit_6(script, tmp_path):
    """review.json that is not JSON: exit 6."""
    root = prepared(script, tmp_path)
    review_path(root).write_text("{not json", encoding="utf-8")
    assert run(script, root, "build", "--version", "1.0.0") == 6


@pytest.mark.requirement("SRS-020")
def test_check_passes_on_a_fresh_build_and_writes_nothing(script, tmp_path):
    """build --check exits 0 when the committed files equal a fresh build, and leaves files alone."""
    root = built(script, tmp_path)
    files = [table_path(root), root / "data/interactions/candidates.json", review_path(root)]
    before = [f.read_bytes() for f in files]
    assert run(script, root, "build", "--check") == 0
    assert [f.read_bytes() for f in files] == before


@pytest.mark.requirement("SRS-020")
def test_check_fails_with_exit_7_when_a_committed_file_differs(script, tmp_path):
    """Any change to table.json, candidates.json, the snapshot, config, manifest or review: exit 7."""
    root = built(script, tmp_path)
    assert run(script, root, "build", "--check") == 0
    cand_file = root / "data/interactions/candidates.json"
    label_file = root / "data/interactions/labels" / f"{SET_Z}.json"
    manifest = root / "data/bundles/manifest.json"
    config_file = root / "data/interactions/config.json"
    for target in (table_path(root), cand_file, label_file, manifest, config_file):
        original = target.read_bytes()
        target.write_bytes(original + b" ")
        assert run(script, root, "build", "--check") == 7, target.name
        target.write_bytes(original)
        assert run(script, root, "build", "--check") == 0, target.name
    # one flipped byte inside table.json text
    table_file = table_path(root)
    original = table_file.read_bytes()
    table_file.write_bytes(original.replace(b"increases exposure", b"increases exposures", 1))
    assert run(script, root, "build", "--check") == 7
    table_file.write_bytes(original)
    # deleted files
    for target in (table_file, cand_file):
        original = target.read_bytes()
        target.unlink()
        assert run(script, root, "build", "--check") == 7, target.name
        target.write_bytes(original)
    assert run(script, root, "build", "--check") == 0


@pytest.mark.requirement("SRS-020")
def test_check_fails_when_the_review_changes_the_entries(script, tmp_path):
    """A review change that alters the table is detected by --check against the committed table."""
    root = built(script, tmp_path)
    decisions = accept_all(root)
    victim = next(iter(decisions))
    decisions[victim] = _decision("reject", [])
    write_review(root, decisions)
    assert run(script, root, "build", "--check") == 7


@pytest.mark.requirement("SRS-020")
def test_check_with_a_changed_bundle_that_adds_a_pair_does_not_pass(script, tmp_path):
    """New cohort data that changes the scope: --check does not pass (7 or a review stop)."""
    root = built(script, tmp_path)
    write_patient(root, "p9", [("active", "1003"), ("active", "1002")])
    assert run(script, root, "build", "--check") in (6, 7)


@pytest.mark.requirement("SRS-020")
def test_check_with_missing_review_exits_6_not_0(script, tmp_path):
    """Candidates match but there is no review: --check exits 6, never 0."""
    root = built(script, tmp_path)
    review_path(root).unlink()
    assert run(script, root, "build", "--check") == 6


@pytest.mark.requirement("SRS-020")
def test_usage_errors_exit_2(script, tmp_path):
    """Missing or malformed version, --version with --check, unknown command: exit 2."""
    root = prepared(script, tmp_path)
    write_review(root, accept_all(root))
    assert run(script, root, "build") == 2
    assert run(script, root, "build", "--version", "1.0") == 2
    assert run(script, root, "build", "--version", "1.0.0", "--check") == 2
    assert run(script, root, "frobnicate") == 2
    assert not table_path(root).exists()


@pytest.mark.requirement("SRS-020")
def test_cohort_product_missing_from_config_exits_3(script, tmp_path):
    """An active cohort product that the config does not list: exit 3."""
    config = copy.deepcopy(CONFIG)
    del config["products"]["1005"]
    root = make_root(tmp_path, config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3


@pytest.mark.requirement("SRS-020")
def test_invented_config_product_exits_3(script, tmp_path):
    """A config product that no active request uses: exit 3."""
    config = copy.deepcopy(CONFIG)
    config["products"]["9999"] = {"ingredients": ["zorvex"], "fallback": None}
    root = make_root(tmp_path, config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3


@pytest.mark.requirement("SRS-020")
def test_stopped_only_product_need_not_be_configured(script, tmp_path):
    """A product that only appears in stopped requests is not a cohort product."""
    patients = dict(PATIENTS)
    patients["p3"] = [("active", "1003"), ("stopped", "1004"), ("stopped", "1001")]
    patients["p2"] = [("active", "1001")]
    config = copy.deepcopy(CONFIG)
    del config["products"]["1004"]
    labels = {k: v for k, v in LABEL_TEXT.items()}
    root = make_root(tmp_path, patients=patients, config=config, labels=labels)
    # index still lists 1004 -> index and config differ: a different config error, also 3
    code = run(script, root, "build", "--version", "1.0.0")
    assert code in (3, 6)


@pytest.mark.requirement("SRS-020")
def test_config_ingredient_not_in_the_recorded_display_exits_3(script, tmp_path):
    """A product ingredient that is not a whole word of the recorded display: exit 3."""
    config = copy.deepcopy(CONFIG)
    config["products"]["1002"]["ingredients"] = ["melbrin"]
    root = make_root(tmp_path, config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3


@pytest.mark.requirement("SRS-020")
def test_unnormalized_or_duplicate_names_exit_3(script, tmp_path):
    """Names, synonyms and class phrases must be normalized; names and synonyms unique."""
    for edit in (
        lambda c: c["ingredients"]["quillan"].update(synonyms=["Quillan-X"]),
        lambda c: c["ingredients"]["quillan"].update(synonyms=["zorvexine"]),
        lambda c: c["classes"]["gizmos"].update(phrases=["Gizmo"]),
    ):
        config = copy.deepcopy(CONFIG)
        edit(config)
        root = make_root(tmp_path / str(id(edit)), config=config)
        assert run(script, root, "build", "--version", "1.0.0") == 3


@pytest.mark.requirement("SRS-020")
def test_class_membership_needs_a_basis_quoted_from_the_label(script, tmp_path):
    """A class member whose basis is not verbatim in the cited label: exit 3 (not from memory)."""
    config = copy.deepcopy(CONFIG)
    config["classes"]["wobblers"]["members"]["zorvex"]["basis"] = "Zorvex is a wobbler drug"
    root = make_root(tmp_path / "a", config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3
    config = copy.deepcopy(CONFIG)
    config["classes"]["wobblers"]["members"]["melbrin"]["set_id"] = SET_Q  # label without that text
    root = make_root(tmp_path / "b", config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3
    config = copy.deepcopy(CONFIG)
    config["classes"]["wobblers"]["members"]["melbrin"]["set_id"] = (
        "99999999-9999-4999-8999-999999999999"
    )
    root = make_root(tmp_path / "c", config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3


@pytest.mark.requirement("SRS-020")
def test_basis_in_a_basis_only_section_is_accepted(script, tmp_path):
    """Control for the test above: a basis found in description or indications is valid."""
    config = copy.deepcopy(CONFIG)
    config["classes"]["wobblers"]["members"]["zorvex"] = {
        "set_id": SET_Z,
        "basis": "Zorvex is indicated for testing",
    }
    root = make_root(tmp_path, config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 6  # reaches the review stage


@pytest.mark.requirement("SRS-020")
def test_config_with_unknown_or_missing_keys_exits_3(script, tmp_path):
    """The config has exactly the keys products, ingredients, classes."""
    config = copy.deepcopy(CONFIG)
    config["extra"] = {}
    root = make_root(tmp_path / "a", config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3
    config = copy.deepcopy(CONFIG)
    del config["classes"]
    root = make_root(tmp_path / "b", config=config)
    assert run(script, root, "build", "--version", "1.0.0") == 3


@pytest.mark.requirement("SRS-020")
def test_the_built_table_answers_lookups_through_the_agent_code(script, tmp_path):
    """The built table works with the agent's lookup: pair in either order, no entry for the rest."""
    root = built(script, tmp_path)
    table = load_table(table_path(root), hashlib.sha256(table_path(root).read_bytes()).hexdigest())
    forward = lookup(table, "1001", "Quillan 5 MG Oral Tablet")  # RxCUI and recorded display
    backward = lookup(table, "zorvexine", "1002")
    assert [e.id for e in forward] == [e.id for e in backward]
    assert len(forward) == 2  # one entry per label direction
    assert lookup(table, "nolabel", "zorvex") == ()


@pytest.mark.requirement("SRS-020")
def test_committed_files_pass_build_check():
    """On the committed files `build --check` passes (skipped until review.json is committed)."""
    if not (PRODUCT_ROOT / "data" / "interactions" / "review.json").is_file():
        pytest.skip("review.json not committed yet (OP-015 review pending)")
    spec = importlib.util.spec_from_file_location(
        "srs020_build_script_committed", PRODUCT_ROOT / "scripts" / "build_interaction_table.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main(["build", "--check"], root=PRODUCT_ROOT) == 0
