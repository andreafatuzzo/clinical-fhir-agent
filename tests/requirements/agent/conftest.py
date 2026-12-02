"""Recording fake FHIR server and in-process MCP caller for the M1 requirement tests.

Design: docs/regulatory/architecture.md section 4.2.11. The fake is an
``httpx.MockTransport`` handler that records ``(method, url)`` of every request and
answers from hand-written in-memory resources (searchset bundles; ``_id``, ``patient``,
``name``, ``birthdate`` honoured; ``next`` links when more than 200 matches).
Expectations are computed by the tests from their own fixtures.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import anyio
import httpx
import pytest
from mcp import Client

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.mcp_server.server import build_server

BASE = "http://localhost:8080/fhir"
PAGE = 200

PATIENT_TOOLS = [
    "get_patient_overview",
    "get_medications",
    "get_observations",
    "get_conditions",
    "get_allergies",
    "get_encounters",
]

# Resource type queried by each patient-scoped tool and the search parameter naming the patient.
TOOL_TYPE = {
    "get_medications": "MedicationRequest",
    "get_observations": "Observation",
    "get_conditions": "Condition",
    "get_allergies": "AllergyIntolerance",
    "get_encounters": "Encounter",
}


def patient(pid: str, family: str = "Smith", given: str = "Ann", birth: str = "1970-01-02") -> dict:
    return {
        "resourceType": "Patient",
        "id": pid,
        "name": [{"use": "official", "family": family, "given": [given]}],
        "gender": "female",
        "birthDate": birth,
    }


def _subject_ref(res: dict) -> str | None:
    node = res.get("patient") if res["resourceType"] == "AllergyIntolerance" else res.get("subject")
    return node.get("reference") if isinstance(node, dict) else None


def observation(oid: str, pid: str, when: str = "2020-01-01T00:00:00+00:00") -> dict:
    return {
        "resourceType": "Observation",
        "id": oid,
        "status": "final",
        "code": {"coding": [{"system": "http://loinc.org", "code": "4548-4", "display": "A1c"}]},
        "subject": {"reference": f"Patient/{pid}"},
        "effectiveDateTime": when,
        "valueQuantity": {"value": 6.1, "unit": "%"},
    }


def medication_request(mid: str, pid: str, med_ref: str | None = None) -> dict:
    res: dict = {
        "resourceType": "MedicationRequest",
        "id": mid,
        "status": "active",
        "intent": "order",
        "subject": {"reference": f"Patient/{pid}"},
        "authoredOn": "2021-03-04T10:00:00+00:00",
    }
    if med_ref:
        res["medicationReference"] = {"reference": med_ref}
    else:
        res["medicationCodeableConcept"] = {
            "coding": [{"system": "x", "code": "1", "display": "D"}]
        }
    return res


def medication(mid: str) -> dict:
    return {
        "resourceType": "Medication",
        "id": mid,
        "code": {
            "coding": [
                {
                    "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                    "code": "7",
                    "display": "M",
                }
            ]
        },
    }


def condition(cid: str, pid: str) -> dict:
    return {
        "resourceType": "Condition",
        "id": cid,
        "clinicalStatus": {"coding": [{"system": "s", "code": "active"}]},
        "code": {
            "coding": [
                {"system": "http://snomed.info/sct", "code": "44054006", "display": "Diabetes"}
            ]
        },
        "subject": {"reference": f"Patient/{pid}"},
        "onsetDateTime": "2015-05-05T00:00:00+00:00",
    }


def allergy(aid: str, pid: str) -> dict:
    return {
        "resourceType": "AllergyIntolerance",
        "id": aid,
        "code": {"coding": [{"system": "s", "code": "c", "display": "Peanut"}]},
        "patient": {"reference": f"Patient/{pid}"},
        "recordedDate": "2019-01-01T00:00:00+00:00",
    }


def encounter(eid: str, pid: str) -> dict:
    return {
        "resourceType": "Encounter",
        "id": eid,
        "status": "finished",
        "class": {"system": "s", "code": "AMB"},
        "subject": {"reference": f"Patient/{pid}"},
        "period": {"start": "2022-02-02T08:00:00+00:00", "end": "2022-02-02T09:00:00+00:00"},
    }


class FakeFhir:
    """Recording fake server plus an in-process MCP caller."""

    def __init__(self) -> None:
        self.resources: list[dict] = []
        self.requests: list[tuple[str, str]] = []
        self.leak_other_patients = False  # ignore the patient filter (server fault)
        self.fail_with: Callable[[httpx.Request], httpx.Response] | None = None
        self.fail_on_request_number: int | None = None  # 1-based
        self.returned: list[dict] = []  # resources the fake returned (all calls)
        self._pages: dict[str, list[dict]] = {}

    # --- server side -------------------------------------------------------
    def add(self, *resources: dict) -> None:
        self.resources.extend(resources)

    def _bundle(self, entries: list[dict], next_url: str | None = None) -> httpx.Response:
        body: dict = {"resourceType": "Bundle", "type": "searchset", "entry": entries}
        if next_url:
            body["link"] = [{"relation": "next", "url": next_url}]
        return httpx.Response(200, json=body, headers={"content-type": "application/fhir+json"})

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, str(request.url)))
        if self.fail_on_request_number == len(self.requests):
            return httpx.Response(500, json={"resourceType": "OperationOutcome"})
        if self.fail_with is not None:
            return self.fail_with(request)
        params = request.url.params
        path = request.url.path
        if path.rstrip("/") == "/fhir" and "_token" in params:
            return self._serve_page(params["_token"], int(params["_offset"]))
        rtype = path.rsplit("/", 1)[-1]
        matches = [r for r in self.resources if r["resourceType"] == rtype]
        if "_id" in params:
            matches = [r for r in matches if r["id"] == params["_id"]]
        if "patient" in params and not self.leak_other_patients:
            matches = [r for r in matches if _subject_ref(r) == params["patient"]]
        if rtype == "Patient":
            for word in params.get_list("name"):
                matches = [r for r in matches if word.lower() in json.dumps(r["name"]).lower()]
            if "birthdate" in params:
                matches = [r for r in matches if r["birthDate"] == params["birthdate"]]
        included: list[dict] = []
        if rtype == "MedicationRequest" and "_include" in params:
            ids = {
                r["medicationReference"]["reference"].split("/")[1]
                for r in matches
                if "medicationReference" in r
            }
            included = [
                r for r in self.resources if r["resourceType"] == "Medication" and r["id"] in ids
            ]
        token = f"t{len(self._pages)}"
        self._pages[token] = matches
        return self._serve_page(token, 0, included)

    def _serve_page(
        self, token: str, offset: int, included: list[dict] | None = None
    ) -> httpx.Response:
        matches = self._pages[token]
        chunk = matches[offset : offset + PAGE]
        self.returned.extend(chunk)
        entries = [{"resource": r, "search": {"mode": "match"}} for r in chunk]
        for r in included or []:
            self.returned.append(r)
            entries.append({"resource": r, "search": {"mode": "include"}})
        nxt = None
        if offset + PAGE < len(matches):
            nxt = f"{BASE}?_token={token}&_offset={offset + PAGE}"
        return self._bundle(entries, nxt)

    # --- client side -------------------------------------------------------
    def reader(self) -> FhirClient:
        return FhirClient(FhirSettings(), transport=httpx.MockTransport(self.handler))

    async def _call(self, name: str, args: dict) -> Any:
        async with Client(build_server(self.reader())) as c:
            return await c.call_tool(name, args)

    def call_raw(self, name: str, args: dict) -> Any:
        async def run() -> Any:
            return await self._call(name, args)

        return anyio.run(run)

    def call(self, name: str, args: dict) -> tuple[bool, dict]:
        """Return ``(is_error, envelope)`` for a tool call."""
        res = self.call_raw(name, args)
        text = res.content[0].text
        try:
            return bool(res.is_error), json.loads(text)
        except json.JSONDecodeError:  # rejected by the SDK's schema validation: plain text
            return bool(res.is_error), {"sdk_error": text}

    def tool_names(self) -> list[str]:
        async def run() -> list[str]:
            async with Client(build_server(self.reader())) as c:
                return [t.name for t in (await c.list_tools()).tools]

        return anyio.run(run)

    @property
    def methods(self) -> set[str]:
        return {m for m, _ in self.requests}

    def list_requests(self) -> list[tuple[str, str]]:
        """Requests other than the patient existence check."""
        return [(m, u) for m, u in self.requests if "/Patient?" not in u or "_id=" not in u]


@pytest.fixture
def fake() -> Iterator[FakeFhir]:
    yield FakeFhir()


@pytest.fixture
def make() -> SimpleNamespace:
    """Resource builders (``make.patient(...)``, ``make.observation(...)``, ...)."""
    return SimpleNamespace(
        patient=patient,
        observation=observation,
        medication_request=medication_request,
        medication=medication,
        condition=condition,
        allergy=allergy,
        encounter=encounter,
    )
