"""System test for SRS-009 (values as recorded) against the local HAPI FHIR server.

For every cohort patient and every list tool (unfiltered), plus one call per filter
parameter on one patient, the items returned through an in-process ``mcp.Client`` are
compared with values the test computes itself from the committed bundles in
``data/bundles``. Nothing is imported from ``fhir_agent.tools``: the test reads the
bundle files with ``json``, selects resources by type and patient reference, and holds
its own copy of the element table of architecture section 4.2.7.

Equality is JSON equality of the projected elements, compared through a canonical dump
so that ``6`` and ``6.0`` differ and strings (dates included) are compared exactly.
A difference is either a projection defect or a change the server made to stored values.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.mcp_server.server import build_server

LIMIT = 50

# Own copy of the element table (architecture 4.2.7). A name ending in "[x]" is a choice element.
ELEMENTS: dict[str, list[str]] = {
    "Patient": ["name", "gender", "birthDate", "deceased[x]"],
    "MedicationRequest": [
        "status",
        "intent",
        "category",
        "medication[x]",
        "authoredOn",
        "dosageInstruction",
        "reasonCode",
        "reasonReference",
    ],
    "Observation": [
        "status",
        "category",
        "code",
        "effective[x]",
        "value[x]",
        "dataAbsentReason",
        "interpretation",
        "referenceRange",
        "component",
    ],
    "Condition": [
        "clinicalStatus",
        "verificationStatus",
        "category",
        "code",
        "onset[x]",
        "abatement[x]",
        "recordedDate",
    ],
    "AllergyIntolerance": [
        "clinicalStatus",
        "verificationStatus",
        "type",
        "category",
        "criticality",
        "code",
        "onset[x]",
        "recordedDate",
        "reaction",
    ],
    "Encounter": ["status", "class", "type", "period", "reasonCode", "reasonReference"],
}
TOOLS = {
    "get_medications": "MedicationRequest",
    "get_observations": "Observation",
    "get_conditions": "Condition",
    "get_allergies": "AllergyIntolerance",
    "get_encounters": "Encounter",
}


def canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def project(res: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"reference": f"{res['resourceType']}/{res['id']}", "id": res["id"]}
    for element in ELEMENTS[res["resourceType"]]:
        if element.endswith("[x]"):
            stem = element[:-3]
            for key, val in res.items():
                if key.startswith(stem) and len(key) > len(stem) and key[len(stem)].isupper():
                    out[key] = val
        elif element in res:
            out[element] = res[element]
    return out


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def sort_value(res: dict[str, Any]) -> str | None:
    t = res["resourceType"]
    if t == "MedicationRequest":
        return res.get("authoredOn")
    if t == "Observation":
        return res.get("effectiveDateTime") or res.get("effectivePeriod", {}).get("start")
    if t == "Condition":
        return res.get("onsetDateTime") or res.get("recordedDate")
    if t == "AllergyIntolerance":
        return res.get("recordedDate")
    return res.get("period", {}).get("start")


def ordered(resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Most recent first; missing or unparseable last; ties by reference ascending."""
    by_ref = sorted(resources, key=lambda r: f"{r['resourceType']}/{r['id']}")

    def key(r: dict[str, Any]) -> tuple[int, float]:
        dt = _parse(sort_value(r))
        return (1, 0.0) if dt is None else (0, -dt.timestamp())

    return sorted(by_ref, key=key)


class Cohort:
    """Own reading of the committed bundles."""

    def __init__(self, bundles_dir: Path) -> None:
        self.patients: dict[str, dict[str, Any]] = {}
        self.by_patient: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self.medications: dict[str, dict[str, Any]] = {}
        for path in sorted(bundles_dir.glob("patient-*.json")):
            for entry in json.loads(path.read_text(encoding="utf-8")).get("entry", []):
                res = entry["resource"]
                rtype = res["resourceType"]
                if rtype == "Patient":
                    self.patients[res["id"]] = res
                elif rtype == "Medication":
                    self.medications[res["id"]] = res
                elif rtype in TOOLS.values():
                    node = res["patient"] if rtype == "AllergyIntolerance" else res["subject"]
                    ref = node["reference"]
                    assert ref.startswith("Patient/")
                    self.by_patient[ref.split("/", 1)[1]][rtype].append(res)

    def expected_item(self, res: dict[str, Any]) -> dict[str, Any]:
        item = project(res)
        if res["resourceType"] == "MedicationRequest" and "medicationReference" in res:
            ref = res["medicationReference"]["reference"]
            med = self.medications[ref.split("/", 1)[1]]
            item["resolvedMedication"] = {"reference": ref, "code": med["code"]}
        return item


@pytest.fixture(scope="module")
def cohort(bundles_dir: Path) -> Cohort:
    return Cohort(bundles_dir)


def _check(
    label: str,
    env: dict[str, Any],
    expected: list[dict[str, Any]],
    cohort: Cohort,
    problems: list[str],
) -> None:
    if env["status"] != "ok":
        problems.append(f"{label}: error result {env['error']}")
        return
    exp = [cohort.expected_item(r) for r in ordered(expected)]
    if env["total"] != len(exp):
        problems.append(f"{label}: total {env['total']} != expected {len(exp)}")
    want = exp[:LIMIT]
    got = env["items"]
    if [i["reference"] for i in got] != [i["reference"] for i in want]:
        problems.append(
            f"{label}: references differ (got {len(got)}, expected {len(want)}); "
            f"first got {[i['reference'] for i in got[:2]]}, "
            f"first expected {[i['reference'] for i in want[:2]]}"
        )
        return
    if env["complete"] != (len(exp) <= LIMIT):
        problems.append(f"{label}: complete={env['complete']} with {len(exp)} expected")
    for g, w in zip(got, want, strict=True):
        if canon(g) != canon(w):
            problems.append(
                f"{label} {g['reference']}: item differs; got {canon(g)[:300]}; expected {canon(w)[:300]}"
            )
        elif list(g) != list(w):
            problems.append(f"{label} {g['reference']}: key order {list(g)} != {list(w)}")


def _date_ge(dt: datetime | None, lo: datetime) -> bool:
    return dt is not None and dt >= lo


def _filter_cases(
    cohort: Cohort, pid: str
) -> list[tuple[str, str, dict[str, Any], list[dict[str, Any]]]]:
    """(label, tool, arguments, expected resources) for one call per filter parameter."""
    res = cohort.by_patient[pid]
    cases: list[tuple[str, str, dict[str, Any], list[dict[str, Any]]]] = []
    cases.append(
        (
            "medications status=active",
            "get_medications",
            {"patient_id": pid, "status": "active"},
            [r for r in res["MedicationRequest"] if r["status"] == "active"],
        )
    )
    obs = res["Observation"]
    cases.append(
        (
            "observations category=laboratory",
            "get_observations",
            {"patient_id": pid, "category": "laboratory"},
            [
                r
                for r in obs
                if any(
                    c.get("code") == "laboratory"
                    for cat in r.get("category", [])
                    for c in cat.get("coding", [])
                )
            ],
        )
    )
    first = next(r for r in obs if "code" in r and r["code"].get("coding"))
    coding = first["code"]["coding"][0]
    cases.append(
        (
            "observations code=system|code",
            "get_observations",
            {"patient_id": pid, "code": f"{coding['system']}|{coding['code']}"},
            [
                r
                for r in obs
                if any(
                    c.get("system") == coding["system"] and c.get("code") == coding["code"]
                    for c in r["code"].get("coding", [])
                )
            ],
        )
    )
    dated = sorted(_parse(r["effectiveDateTime"]) for r in obs if "effectiveDateTime" in r)  # type: ignore[type-var]
    mid = dated[len(dated) // 2]
    day = mid.astimezone(UTC).date()
    lo = datetime(day.year, day.month, day.day, tzinfo=UTC)
    hi = lo + timedelta(days=1)
    cases.append(
        (
            f"observations date_from={day}",
            "get_observations",
            {"patient_id": pid, "date_from": day.isoformat()},
            [r for r in obs if _date_ge(_parse(r.get("effectiveDateTime")), lo)],
        )
    )
    cases.append(
        (
            f"observations date_to={day}",
            "get_observations",
            {"patient_id": pid, "date_to": day.isoformat()},
            [r for r in obs if (d := _parse(r.get("effectiveDateTime"))) is not None and d < hi],
        )
    )
    cases.append(
        (
            "conditions clinical_status=active",
            "get_conditions",
            {"patient_id": pid, "clinical_status": "active"},
            [
                r
                for r in res["Condition"]
                if any(
                    c.get("code") == "active" for c in r.get("clinicalStatus", {}).get("coding", [])
                )
            ],
        )
    )
    enc = res["Encounter"]
    edays = sorted(_parse(r["period"]["start"]) for r in enc)  # type: ignore[type-var]
    eday = edays[len(edays) // 2].astimezone(UTC).date()
    elo = datetime(eday.year, eday.month, eday.day, tzinfo=UTC)
    ehi = elo + timedelta(days=1)

    def overlaps_from(r: dict[str, Any]) -> bool:
        end = _parse(r["period"].get("end"))
        return end is None or end >= elo

    def overlaps_to(r: dict[str, Any]) -> bool:
        start = _parse(r["period"].get("start"))
        return start is None or start < ehi

    cases.append(
        (
            f"encounters date_from={eday}",
            "get_encounters",
            {"patient_id": pid, "date_from": eday.isoformat()},
            [r for r in enc if overlaps_from(r)],
        )
    )
    cases.append(
        (
            f"encounters date_to={eday}",
            "get_encounters",
            {"patient_id": pid, "date_to": eday.isoformat()},
            [r for r in enc if overlaps_to(r)],
        )
    )
    return cases


@pytest.mark.needs_fhir
@pytest.mark.requirement("SRS-009")
def test_every_tool_returns_values_as_recorded(cohort: Cohort) -> None:
    """All patients x all tools (unfiltered) and one call per filter parameter match the bundles.

    Also: ``search_patients`` by family name returns the cohort patients with that name and
    the Patient projection as recorded; ``get_patient_overview`` equals the Patient projection.
    """
    assert len(cohort.patients) >= 50
    problems: list[str] = []
    calls = 0
    started = time.monotonic()

    async def run() -> None:
        nonlocal calls
        with FhirClient(FhirSettings.from_env()) as reader:
            async with Client(build_server(reader)) as client:

                async def call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
                    nonlocal calls
                    calls += 1
                    res = await client.call_tool(tool, args)
                    return json.loads(res.content[0].text)  # type: ignore[no-any-return,union-attr]

                for pid, patient in sorted(cohort.patients.items()):
                    env = await call("get_patient_overview", {"patient_id": pid})
                    _check(f"{pid} overview", env, [patient], cohort, problems)
                    for tool, rtype in TOOLS.items():
                        env = await call(tool, {"patient_id": pid})
                        _check(
                            f"{pid} {tool}", env, cohort.by_patient[pid][rtype], cohort, problems
                        )

                busiest = max(
                    cohort.patients, key=lambda p: len(cohort.by_patient[p]["Observation"])
                )
                for label, tool, args, expected in _filter_cases(cohort, busiest):
                    env = await call(tool, args)
                    _check(f"{busiest} {label}", env, expected, cohort, problems)

                # search_patients: items are the Patient projection of every matching cohort patient
                sample = sorted(cohort.patients.values(), key=lambda p: p["id"])[0]
                family = sample["name"][0]["family"]
                env = await call("search_patients", {"name": family})
                matching = [
                    p
                    for p in cohort.patients.values()
                    if any(n.get("family") == family for n in p["name"])
                ]
                got = {i["reference"]: i for i in env["items"]}
                if set(got) != {f"Patient/{p['id']}" for p in matching}:
                    problems.append(f"search_patients {family}: references {sorted(got)}")
                for p in matching:
                    want = {
                        k: v
                        for k, v in project(p).items()
                        if k in ("reference", "id", "name", "gender", "birthDate")
                    }
                    item = got.get(f"Patient/{p['id']}")
                    if item is None or canon({k: item.get(k) for k in want}) != canon(want):
                        problems.append(f"search_patients {p['id']}: item differs")

    anyio.run(run)
    elapsed = time.monotonic() - started
    print(f"SRS-009: {calls} tool calls in {elapsed:.1f} s")
    assert not problems, f"{len(problems)} difference(s):\n" + "\n".join(problems[:25])
