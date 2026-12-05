"""Fixtures of the eval requirement tests: a cohort with invented content (SRS-021, SRS-022).

Four patients written as bundles with a manifest built by ``build_manifest``, and a fixture
interaction table with its own digest. Reference date 2027-03-15, so the 12-month window
starts 2026-03-15. Nothing here reads the committed cohort, the committed table or the
committed datasets. What each patient is meant to exercise:

- ZELDA: complete record; a listed interaction pair (the only active pair).
- YORICK: two weights at the same instant with different values; an encounter one day after
  the window start; two active requests with the same display; no allergy record.
- XIMENA: two heights whose local dates and instants order differently; an unlisted pair.
- WENDELL: no gender; an active request whose code the table does not know.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fhir_agent.fhir.manifest import GeneratorInfo, build_manifest, manifest_to_bytes
from fhir_agent.llm.types import LLMTurn, StopKind, TokenUsage, ToolCall
from fhir_agent_eval.budget import Prices
from fhir_agent_eval.items import Category, Expected, ExpectedValue, Item

REFERENCE = date(2027, 3, 15)
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"

ZELDA, YORICK, XIMENA, WENDELL = "rq-zelda", "rq-yorick", "rq-ximena", "rq-wendell"
ALL_PATIENTS = (ZELDA, YORICK, XIMENA, WENDELL)

# code, recorded display
BORBASTATIN = ("900001", "Borbastatin 10 MG Oral Tablet")
QUILODIPINE = ("900002", "Quilodipine 5 MG Oral Tablet")
PARAFEN = ("900003", "Parafen 325 MG Oral Tablet")
UNKNOWN = ("999999", "Madeupstatin 1 MG Oral Tablet")
OLDDRUG = ("900004", "Oldpril 20 MG Oral Tablet")

TABLE_DATA: dict[str, Any] = {
    "table_version": "3.2.1",
    "sources": {
        "src1": {
            "citation": "Invented Source 2020",
            "url": "https://example.test/src1",
            "licence": "CC0",
            "accessed": "2026-01-02",
            "set_id": "0a1b2c3d-0000-4000-8000-0123456789ab",
            "spl_version": "7",
            "effective_time": "20200102",
        }
    },
    "ingredients": {
        "borbastatin": {"rxnorm_codes": ["900001"], "synonyms": []},
        "quilodipine": {"rxnorm_codes": ["900002"], "synonyms": []},
        "parafen": {"rxnorm_codes": ["900003"], "synonyms": []},
    },
    "entries": [
        {
            "id": "borba-quilo",
            "drug_a": {"label": "Borbastatin", "ingredients": ["borbastatin"]},
            "drug_b": {"label": "Quilodipine", "ingredients": ["quilodipine"]},
            "interaction": "Increased exposure",
            "severity": "label section: Warnings",
            "source": "src1",
            "source_location": "Table 2, row 4",
            "added_in": "1.0.0",
        }
    ],
}


def _concept(system: str, code: str, display: str) -> dict[str, Any]:
    return {"coding": [{"system": system, "code": code, "display": display}], "text": display}


def _patient(
    pid: str, family: str, given: str, birth: str | None, gender: str | None
) -> dict[str, Any]:
    patient: dict[str, Any] = {
        "resourceType": "Patient",
        "id": pid,
        "name": [{"use": "official", "family": family, "given": [given]}],
    }
    if birth is not None:
        patient["birthDate"] = birth
    if gender is not None:
        patient["gender"] = gender
    return patient


def _obs(
    pid: str, oid: str, code: str, display: str, value: str, unit: str, when: str
) -> dict[str, Any]:
    return {
        "resourceType": "Observation",
        "id": oid,
        "code": _concept("http://loinc.org", code, display),
        "subject": {"reference": f"Patient/{pid}"},
        "effectiveDateTime": when,
        # a JSON number token as recorded, written by _dump
        "valueQuantity": {"value": f"@@{value}@@", "unit": unit, "code": unit},
    }


def _request(
    pid: str, rid: str, status: str, drug: tuple[str, str], medication_id: str | None = None
) -> list[dict[str, Any]]:
    request: dict[str, Any] = {
        "resourceType": "MedicationRequest",
        "id": rid,
        "status": status,
        "subject": {"reference": f"Patient/{pid}"},
    }
    if medication_id is None:
        request["medicationCodeableConcept"] = _concept(RXNORM, *drug)
        return [request]
    request["medicationReference"] = {"reference": f"Medication/{medication_id}"}
    medication = {
        "resourceType": "Medication",
        "id": medication_id,
        "code": _concept(RXNORM, *drug),
    }
    return [medication, request]


def _condition(
    pid: str, cid: str, status: str, code: str, display: str, onset: str
) -> dict[str, Any]:
    return {
        "resourceType": "Condition",
        "id": cid,
        "clinicalStatus": {"coding": [{"code": status}]},
        "code": _concept("http://snomed.info/sct", code, display),
        "subject": {"reference": f"Patient/{pid}"},
        "onsetDateTime": onset,
    }


def _encounter(pid: str, eid: str, start: str) -> dict[str, Any]:
    return {
        "resourceType": "Encounter",
        "id": eid,
        "subject": {"reference": f"Patient/{pid}"},
        "period": {"start": start},
    }


def fixture_resources() -> dict[str, list[dict[str, Any]]]:
    weight = ("29463-7", "Body Weight")
    height = ("8302-2", "Body Height")
    zelda: list[dict[str, Any]] = [
        _patient(ZELDA, "Quill7", "Zelda3", "1971-08-09", "female"),
        _obs(ZELDA, "oz1", *weight, "91.25", "kg", "2027-01-20T10:00:00+01:00"),
        _obs(ZELDA, "oz2", *weight, "88", "kg", "2026-06-01T10:00:00+02:00"),
        _obs(ZELDA, "oz3", *weight, "85.5", "kg", "2024-02-02T10:00:00+01:00"),
        # Gout: active twice (one onset in the window, one long before); Cough: resolved
        _condition(ZELDA, "cz1", "active", "90001", "Gout (disorder)", "2026-10-10T08:00:00Z"),
        _condition(ZELDA, "cz2", "active", "90001", "Gout (disorder)", "2019-03-01T08:00:00Z"),
        _condition(ZELDA, "cz3", "resolved", "90002", "Cough (finding)", "2020-01-01T08:00:00Z"),
        _encounter(ZELDA, "ez1", "2026-05-05T09:00:00+02:00"),
        _encounter(ZELDA, "ez2", "2026-09-09T09:00:00+02:00"),
        _encounter(ZELDA, "ez3", "2027-01-20T09:00:00+01:00"),
        _encounter(ZELDA, "ez4", "2025-01-01T09:00:00+01:00"),
        *_request(ZELDA, "rz1", "active", BORBASTATIN),
        *_request(ZELDA, "rz2", "active", QUILODIPINE, medication_id="mz2"),
        *_request(ZELDA, "rz3", "stopped", OLDDRUG),
        {
            "resourceType": "AllergyIntolerance",
            "id": "az1",
            "patient": {"reference": f"Patient/{ZELDA}"},
            "code": _concept("http://snomed.info/sct", "91936005", "Allergy to penicillin"),
        },
    ]
    yorick: list[dict[str, Any]] = [
        _patient(YORICK, "Vane", "Yorick", "1965-02-28", "male"),
        _obs(YORICK, "oy1", *weight, "80", "kg", "2026-04-01T10:00:00Z"),
        _obs(YORICK, "oy2", *weight, "81", "kg", "2026-04-01T10:00:00Z"),
        _encounter(YORICK, "ey1", "2026-03-16T09:00:00Z"),
        _encounter(YORICK, "ey2", "2026-08-01T09:00:00Z"),
        *_request(YORICK, "ry1", "active", BORBASTATIN),
        *_request(YORICK, "ry2", "active", BORBASTATIN),
        {
            "resourceType": "Immunization",
            "id": "iy1",
            "patient": {"reference": f"Patient/{YORICK}"},
            "vaccineCode": _concept("http://hl7.org/fhir/sid/cvx", "140", "Influenza vaccine"),
            "occurrenceDateTime": "2026-10-10T10:00:00Z",
        },
    ]
    ximena: list[dict[str, Any]] = [
        _patient(XIMENA, "Orr", "Ximena", "1990-04-04", "female"),
        # the second value is the later instant (2027-01-01T04:00Z against 2026-12-31T22:30Z)
        # although its local date is the earlier one
        _obs(XIMENA, "ox1", *height, "165.5", "cm", "2027-01-01T00:30:00+02:00"),
        _obs(XIMENA, "ox2", *height, "166", "cm", "2026-12-31T23:00:00-05:00"),
        *_request(XIMENA, "rx1", "active", BORBASTATIN),
        *_request(XIMENA, "rx2", "active", PARAFEN),
    ]
    wendell: list[dict[str, Any]] = [
        _patient(WENDELL, "Park", "Wendell", "1982-12-12", None),
        *_request(WENDELL, "rw1", "active", UNKNOWN),
    ]
    return {ZELDA: zelda, YORICK: yorick, XIMENA: ximena, WENDELL: wendell}


def _dump(resources: list[dict[str, Any]]) -> bytes:
    entries = [{"resource": r, "request": {"method": "PUT"}} for r in resources]
    text = json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": entries}, indent=1)
    return text.replace('"@@', "").replace('@@"', "").encode("utf-8")


@dataclass(frozen=True)
class Cohort:
    """A written fixture: bundle directory, table file and the resources it was made from."""

    root: Path
    table: Path
    resources: dict[str, list[dict[str, Any]]]
    files: dict[str, bytes] = field(default_factory=dict)


def write_cohort(root: Path, resources: dict[str, list[dict[str, Any]]]) -> Cohort:
    root.mkdir(parents=True, exist_ok=True)
    files: dict[str, bytes] = {"organizations.json": b'{"resourceType":"Bundle","entry":[]}'}
    for pid, items in resources.items():
        files[f"patient-{pid}.json"] = _dump(items)
    for name, data in files.items():
        (root / name).write_bytes(data)
    manifest = build_manifest(
        files,
        generator=GeneratorInfo("Synthea", "0.0.0-test", "0" * 64),
        seed=1,
        clinician_seed=1,
        reference_date=REFERENCE,
        configuration={},
    )
    (root / "manifest.json").write_bytes(manifest_to_bytes(manifest))
    table = root.parent / f"{root.name}-table.json"
    table.write_bytes(json.dumps(TABLE_DATA, indent=1).encode("utf-8"))
    return Cohort(root, table, resources, files)


@pytest.fixture
def make_cohort(tmp_path: Path) -> Callable[..., Cohort]:
    """``make_cohort(mutate=None)``: write the fixture cohort; ``mutate`` edits the resources."""
    counter = {"n": 0}

    def make(
        mutate: Callable[[dict[str, list[dict[str, Any]]]], None] | None = None,
    ) -> Cohort:
        counter["n"] += 1
        resources = fixture_resources()
        if mutate is not None:
            mutate(resources)
        return write_cohort(tmp_path / f"cohort{counter['n']}", resources)

    return make


@pytest.fixture
def cohort(make_cohort: Callable[..., Cohort]) -> Cohort:
    return make_cohort()


# --- run records, items and a scripted agent for the runner, scoring and report tests ----------

PROMPT_SHA = "a1" * 32
TOOLS_SHA = "b2" * 32
TABLE_SHA = "c3" * 32
USAGE = {
    "input_tokens": 10000,
    "output_tokens": 2000,
    "cache_creation_input_tokens": 4000,
    "cache_read_input_tokens": 50000,
}
# at the fixture prices (USD per million tokens: 0.10, 0.50, 0.125, 0.01):
# (10000 * 0.10 + 2000 * 0.50 + 4000 * 0.125 + 50000 * 0.01) / 1e6 = 0.003
USAGE_COST = Decimal("0.003")


@pytest.fixture
def prices() -> Prices:
    return Prices(Decimal("0.10"), Decimal("0.50"), Decimal("0.125"), Decimal("0.01"))


def term(label: str, *phrases: str) -> ExpectedValue:
    return ExpectedValue(
        "term", label=label, codes=("c",), match=tuple((p,) for p in phrases or (label.lower(),))
    )


def make_item(
    item_id: str,
    category: Category,
    expected: Expected,
    *,
    template: str | None = None,
    split: str = "dev",
    question: str | None = None,
) -> Item:
    return Item(
        item_id=item_id,
        template=template or item_id.rsplit("-", 1)[0],
        template_version=1,
        category=category,
        split="dev" if split == "dev" else "test",
        patient_ids=("pt-1",),
        question=question or f"question of {item_id}",
        expected=expected,
        basis={},
    )


def make_record(
    answer: str = "",
    citations: tuple[str, ...] = (),
    *,
    refused: bool = False,
    cause: str | None = None,
    raw: dict[str, Any] | None = None,
    retrieved: tuple[str, ...] = (),
    usage: dict[str, int] | None = None,
    duration: float = 1.0,
    tool_calls: int = 0,
    truncated: int = 0,
    provider_error: bool = False,
    run_id: str = "run",
) -> dict[str, Any]:
    """A run record with the fields of architecture 4.3.10 (record version 3) the evaluation reads."""
    raw_answer = raw
    if raw_answer is None and not provider_error:
        raw_answer = {
            "answer": answer,
            "citations": list(citations),
            "refused": refused,
            "refusal_reason": "",
        }
    return {
        "record_version": 3,
        "run_id": run_id,
        "question": "q",
        "reference_date": "2027-03-15",
        "duration_s": duration,
        "model": {"provider": "fake", "settings": {"model_id": "fake-model", "effort": "low"}},
        "digests": {
            "system_prompt_sha256": PROMPT_SHA,
            "tools_sha256": TOOLS_SHA,
            "interaction_table_sha256": TABLE_SHA,
        },
        "tool_names": ["get_x", "submit_answer"],
        "turns": [],
        "tool_calls": [
            {"index": n, "name": "get_x", "complete": n >= truncated} for n in range(tool_calls)
        ],
        "retrieved_references": sorted(retrieved),
        "raw_answer": raw_answer,
        "accepted_answer": {
            "answer": answer,
            "citations": list(citations),
            "refused": refused,
            "refusal_reason": "",
            "refusal_cause": (cause or "model") if refused else None,
        },
        "answer_check": (
            None
            if raw_answer is None
            else {"accepted": True, "ungrounded": [], "detail": "", "discarded": []}
        ),
        "provider_error": (
            {"error_type": "X", "status_code": None, "request_id": None} if provider_error else None
        ),
        "usage_total": dict(usage if usage is not None else USAGE),
    }


def as_line(item_id: str, record: dict[str, Any], repeat: int = 0) -> dict[str, Any]:
    return {"item_id": item_id, "repeat": repeat, "record": record}


class ScriptedAgent:
    """Stand-in for ``Agent``: ``script(call_index, question)`` returns the record to hand back."""

    def __init__(self, script: Callable[[int, str], dict[str, Any]]) -> None:
        self.script = script
        self.questions: list[str] = []
        self.on_call: Callable[[int], None] | None = None

    async def run(self, question: str) -> Any:
        index = len(self.questions)
        self.questions.append(question)
        if self.on_call is not None:
            self.on_call(index)
        record = self.script(index, question)
        return SimpleNamespace(record=SimpleNamespace(to_json=lambda: record))


class StepClock:
    """A clock that advances 7 seconds per reading, so run sets are reproducible."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=7)
        return self.now


def run_meta(split: str = "dev") -> dict[str, Any]:
    return {
        "eval_version": "test",
        "split": split,
        "selection": {"templates": None, "per_template": None, "item_ids": None},
        "model_id": "fake-model",
        "git_commit": "0123456789abcdef0123456789abcdef01234567",
        "git_dirty": False,
        "dataset_sha256": "d4" * 32,
        "build_json_sha256": "e5" * 32,
        "dataset_version": "1.0.0",
        "cohort_manifest_sha256": "f6" * 32,
        "generator": {"name": "Synthea", "version": "9.9.9-test"},
        "seed": 4242,
        "reference_date": "2027-03-15",
        "interaction_table_sha256": TABLE_SHA,
        "table_version": "3.2.1",
        "fhir_verify": True,
        "python": "3.12.0",
    }


def run_set_id(split: str = "dev") -> str:
    return f"20261203T100000Z-{split}"


async def run_set(
    tmp_path: Path,
    items: list[Item],
    agent: ScriptedAgent,
    *,
    n: int = 1,
    split: str = "dev",
    cap: str = "5.00",
    spent: str = "0",
    per_run: str = "0.005",
    meta: dict[str, Any] | None = None,
    max_cost: Decimal | None = None,
) -> Any:
    from fhir_agent_eval.budget import Budget
    from fhir_agent_eval.runner import run_items

    return await run_items(
        items,
        agent,
        n=n,
        budget=Budget("b1", Decimal(cap), Decimal(spent), Decimal(per_run)),
        prices=Prices(Decimal("0.10"), Decimal("0.50"), Decimal("0.125"), Decimal("0.01")),
        run_set_dir=tmp_path / "runs" / run_set_id(split),
        ledger_path=tmp_path / "ledger.jsonl",
        meta=meta if meta is not None else run_meta(split),
        max_cost=max_cost,
        clock=StepClock(),
    )


@pytest.fixture
def kit() -> SimpleNamespace:
    """The helpers above, for tests (conftest functions cannot be imported by name)."""
    return SimpleNamespace(
        term=term,
        make_item=make_item,
        make_record=make_record,
        as_line=as_line,
        ScriptedAgent=ScriptedAgent,
        StepClock=StepClock,
        run_meta=run_meta,
        run_set_id=run_set_id,
        run_set=run_set,
        USAGE=USAGE,
        USAGE_COST=USAGE_COST,
    )


# --- LLM judge fixtures (SRS-029, SRS-030) -------------------------------------------------------

JUDGE_MODEL = "claude-sonnet-5-5"
NL = chr(10)


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verdict_turn(verdict: str, reason: str = "the reason") -> LLMTurn:
    """A judge turn calling ``submit_verdict`` once; usage costs USAGE_COST at the fixture prices."""
    return LLMTurn(
        StopKind.TOOL_USE,
        "tool_use",
        "",
        (ToolCall("tc1", "submit_verdict", {"verdict": verdict, "reason": reason}),),
        TokenUsage(**USAGE),
        served_model=JUDGE_MODEL,
        request_id="req-1",
    )


def best_two(verdict: str, reason: str = "the reason") -> list[LLMTurn]:
    """The script of one case in which the first two judgments agree (early stop)."""
    return [verdict_turn(verdict, reason), verdict_turn(verdict, reason)]


class StubSession:
    """A ``ToolSession`` returning fixed texts by (tool name, arguments); records the calls."""

    transport = "stub"

    def __init__(self, results: dict[tuple[str, str], str]) -> None:
        self.results = results
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> tuple[Any, ...]:
        return ()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        self.calls.append((name, arguments))
        return self.results[(name, json.dumps(arguments, sort_keys=True))], False


def tool_call_entry(
    index: int, text: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A ``tool_calls`` entry of a record as written by the agent (architecture 4.3.10)."""
    return {
        "index": index,
        "turn": 0,
        "call_id": f"c{index}",
        "name": "get_x",
        "arguments": arguments if arguments is not None else {"patient": "pt-1"},
        "sent": True,
        "blocked": None,
        "is_error": False,
        "status": "ok",
        "total": 1,
        "complete": True,
        "result_sha256": sha_text(text),
        "result_chars": len(text),
        "references": [],
        "duration_s": 0.1,
    }


def current_judge_prompt() -> tuple[str, str]:
    """The packaged judge prompt and its digest, computed here from the documented algorithm
    (architecture 4.6.4): SHA-256 of the canonical JSON of system text, tool and input version."""
    from fhir_agent_eval import judge

    text = (Path(judge.__file__).parent / "judge_prompt.md").read_text("utf-8")
    tool = judge.VERDICT_TOOL
    payload = {
        "system": text,
        "tool": {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema,
            "strict": tool.strict,
        },
        "input_version": judge.JUDGE_INPUT_VERSION,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text, sha_text(canonical)


def judge_pass_meta(
    *,
    purpose: str,
    target: str,
    split: str = "dev",
    prompt_sha: str,
    flagged_run_ids: list[str] | None = None,
    labels_sha256: str | None = None,
    model_id: str = JUDGE_MODEL,
) -> dict[str, Any]:
    """The caller-supplied fields of ``judge.json`` listed in architecture 4.6.6."""
    from fhir_agent_eval import judge

    return {
        "judge_set_id": "20261205T100000Z-judge",
        "purpose": purpose,
        "target": target,
        "split": split,
        "model_id": model_id,
        "settings": judge.judge_settings_json(judge.JUDGE_MODELS[model_id]),
        "judge_prompt_sha256": prompt_sha,
        "judge_input_version": judge.JUDGE_INPUT_VERSION,
        "scoring_version": 4,
        "flagged_run_ids": sorted(flagged_run_ids or []) if purpose == "report" else None,
        "labels_sha256": labels_sha256,
        "budget_id": "m4",
        "prices": {
            "input_per_mtok": "0.10",
            "output_per_mtok": "0.50",
            "cache_write_per_mtok": "0.125",
            "cache_read_per_mtok": "0.01",
        },
        "estimate_usd": "0",
        "git_commit": "0123456789abcdef0123456789abcdef01234567",
        "git_dirty": False,
        "replay": {"runs": 0, "calls": 0, "mismatched_runs": 0},
    }


def judge_prices() -> Prices:
    return Prices(Decimal("0.10"), Decimal("0.50"), Decimal("0.125"), Decimal("0.01"))


@pytest.fixture
def make_calibration(tmp_path: Path) -> Callable[..., Path]:
    """``make_calibration(root, cal_id, labels, verdicts, ...)``: write a calibration directory
    (``sample.json``, ``cases.jsonl``, ``labels.csv``) and run the judge pass over its cases with
    a scripted provider, as ``calibrate judge`` does; returns the directory. ``labels`` are the
    owner labels and ``verdicts`` the verdicts of the (agreeing) first two judgments per case."""
    import anyio

    from fhir_agent.llm.fake import ScriptedProvider
    from fhir_agent_eval import judge
    from fhir_agent_eval.budget import Budget

    def make(
        root: Path,
        cal_id: str,
        labels: list[str],
        verdicts: list[str],
        *,
        sample_prompt_sha: str | None = None,
        judged: bool = True,
    ) -> Path:
        directory = root / cal_id
        directory.mkdir(parents=True)
        prompt, digest = current_judge_prompt()
        recorded = sample_prompt_sha or digest
        ids = [f"C{n:02d}" for n in range(1, len(labels) + 1)]
        settings = judge.judge_settings_json(judge.JUDGE_MODELS[JUDGE_MODEL])
        sample = {
            "calibration_id": cal_id,
            "run_set_id": "20261203T100000Z-dev",
            "seed": 1,
            "real": len(ids),
            "constructed": False,
            "exclude": [],
            "model_id": JUDGE_MODEL,
            "settings": settings,
            "judge_prompt_sha256": recorded,
            "judge_input_version": judge.JUDGE_INPUT_VERSION,
            "scoring_version": 4,
            "cases": [
                {
                    "case_id": c,
                    "run_id": f"run-{c}",
                    "item_id": f"lookup.weight-{c}",
                    "repeat": 0,
                    "source": "run",
                    "type": None,
                    "intended": None,
                    "flags": [],
                    "deterministic_outcome": "incorrect",
                }
                for c in ids
            ],
        }
        (directory / "sample.json").write_text(json.dumps(sample, indent=1) + NL, "utf-8")
        texts = {c: f"case text of {c}" for c in ids}
        rows = [
            {
                "case_id": c,
                "run_id": f"run-{c}",
                "item_id": f"lookup.weight-{c}",
                "repeat": 0,
                "source": "run",
                "input_sha256": sha_text(texts[c]),
                "input_chars": len(texts[c]),
                "truncated": False,
                "input": texts[c],
            }
            for c in ids
        ]
        (directory / "cases.jsonl").write_text(
            "".join(json.dumps(r) + NL for r in rows), "utf-8", newline="\n"
        )
        csv_bytes = (
            "case,label,note\n" + "".join(f"{c},{x},\n" for c, x in zip(ids, labels, strict=True))
        ).encode()
        (directory / "labels.csv").write_bytes(csv_bytes)
        if not judged:
            return directory
        cases = [
            judge.JudgeCase(
                f"run-{c}",
                f"lookup.weight-{c}",
                0,
                c,
                (),
                judge.CaseInput(texts[c], sha_text(texts[c]), len(texts[c]), False),
            )
            for c in ids
        ]
        provider = ScriptedProvider(
            judge.JUDGE_MODELS[JUDGE_MODEL], [[t] for v in verdicts for t in best_two(v)]
        )
        meta = judge_pass_meta(
            purpose="calibration",
            target=cal_id,
            prompt_sha=recorded,
            labels_sha256=hashlib.sha256(csv_bytes).hexdigest(),
        )
        anyio.run(
            lambda: judge.judge_cases(
                cases,
                provider,
                prompt=prompt,
                budget=Budget("m4", Decimal("5.00"), Decimal(0), Decimal("0.02")),
                prices=judge_prices(),
                out_dir=directory,
                ledger_path=root.parent / "cal-ledger.jsonl",
                meta=meta,
                clock=StepClock(),
            )
        )
        return directory

    return make


@pytest.fixture
def judge_kit(kit: SimpleNamespace) -> SimpleNamespace:
    """Helpers of the judge tests, on top of ``kit``."""
    return SimpleNamespace(
        JUDGE_MODEL=JUDGE_MODEL,
        sha_text=sha_text,
        verdict_turn=verdict_turn,
        best_two=best_two,
        StubSession=StubSession,
        tool_call_entry=tool_call_entry,
        current_prompt=current_judge_prompt,
        pass_meta=judge_pass_meta,
        prices=judge_prices,
    )
