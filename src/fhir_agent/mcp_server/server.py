"""MCP registration of the eight tools (SRS-005; architecture.md sections 4.2.2, 4.2.8).

Typed against ``FhirReader`` (GET-only), so no write is reachable from a tool (SRS-005).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated, Final, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from fhir_agent.fhir.client import FhirReader
from fhir_agent.interactions.table import InteractionTable, load_table
from fhir_agent.mcp_server import descriptions as d
from fhir_agent.tools import clinical, interaction
from fhir_agent.tools.result import ErrorCause, ToolError, ToolResult, dumps

_log = logging.getLogger("fhir_agent.mcp_server")

TOOL_NAMES: Final = (
    "search_patients",
    "get_patient_overview",
    "get_medications",
    "get_observations",
    "get_conditions",
    "get_allergies",
    "get_encounters",
    "check_interaction",
)

_ANNOTATIONS: Final = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

PatientId = Annotated[str, Field(description=d.PATIENT_ID)]
DateFrom = Annotated[str | None, Field(description=d.DATE_FROM)]
DateTo = Annotated[str | None, Field(description=d.DATE_TO)]


def _to_call_result(result: ToolResult) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(text=dumps(result))], is_error=result.status == "error"
    )


def _guarded(tool: str, call: Callable[[], ToolResult]) -> CallToolResult:
    """Exception guard: an unexpected failure is an error result, never an empty one."""
    try:
        return _to_call_result(call())
    except Exception as exc:
        _log.exception("tool %s failed", tool)
        error = ToolError(ErrorCause.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"[:500])
        return _to_call_result(ToolResult(tool, None, {}, (), None, 1, error=error))


def build_server(reader: FhirReader, table: InteractionTable | None = None) -> MCPServer:
    """Single place where the tool set is defined (SRS-005, SRS-016).

    ``table`` is the curated interaction table; ``None`` loads the committed one (raises
    ``InteractionTableError`` when it does not match its digest).
    """
    curated = load_table() if table is None else table
    server = MCPServer("clinical-fhir-agent")

    def search_patients(
        name: Annotated[str | None, Field(description=d.SEARCH_NAME)] = None,
        birth_date: Annotated[str | None, Field(description=d.SEARCH_BIRTH_DATE)] = None,
    ) -> CallToolResult:
        return _guarded(
            "search_patients", lambda: clinical.search_patients(reader, name, birth_date)
        )

    def get_patient_overview(patient_id: PatientId) -> CallToolResult:
        return _guarded(
            "get_patient_overview", lambda: clinical.get_patient_overview(reader, patient_id)
        )

    def get_medications(
        patient_id: PatientId,
        status: Annotated[
            Literal[
                "active",
                "on-hold",
                "cancelled",
                "completed",
                "entered-in-error",
                "stopped",
                "draft",
                "unknown",
            ]
            | None,
            Field(description=d.MEDICATION_STATUS),
        ] = None,
    ) -> CallToolResult:
        return _guarded(
            "get_medications", lambda: clinical.get_medications(reader, patient_id, status)
        )

    def get_observations(
        patient_id: PatientId,
        code: Annotated[str | None, Field(description=d.OBSERVATION_CODE)] = None,
        category: Annotated[
            Literal[
                "social-history",
                "vital-signs",
                "imaging",
                "laboratory",
                "procedure",
                "survey",
                "exam",
                "therapy",
                "activity",
            ]
            | None,
            Field(description=d.OBSERVATION_CATEGORY),
        ] = None,
        date_from: DateFrom = None,
        date_to: DateTo = None,
    ) -> CallToolResult:
        return _guarded(
            "get_observations",
            lambda: clinical.get_observations(
                reader, patient_id, code, category, date_from, date_to
            ),
        )

    def get_conditions(
        patient_id: PatientId,
        clinical_status: Annotated[
            Literal["active", "recurrence", "relapse", "inactive", "remission", "resolved"] | None,
            Field(description=d.CONDITION_STATUS),
        ] = None,
    ) -> CallToolResult:
        return _guarded(
            "get_conditions", lambda: clinical.get_conditions(reader, patient_id, clinical_status)
        )

    def get_allergies(patient_id: PatientId) -> CallToolResult:
        return _guarded("get_allergies", lambda: clinical.get_allergies(reader, patient_id))

    def get_encounters(
        patient_id: PatientId, date_from: DateFrom = None, date_to: DateTo = None
    ) -> CallToolResult:
        return _guarded(
            "get_encounters",
            lambda: clinical.get_encounters(reader, patient_id, date_from, date_to),
        )

    def check_interaction(
        drug_a: Annotated[str, Field(description=d.DRUG_TEXT)],
        drug_b: Annotated[str, Field(description=d.DRUG_TEXT)],
    ) -> CallToolResult:
        return _guarded(
            "check_interaction", lambda: interaction.check_interaction(curated, drug_a, drug_b)
        )

    registry: tuple[tuple[Callable[..., CallToolResult], str], ...] = (
        (search_patients, d.SEARCH_PATIENTS),
        (get_patient_overview, d.GET_PATIENT_OVERVIEW),
        (get_medications, d.GET_MEDICATIONS),
        (get_observations, d.GET_OBSERVATIONS),
        (get_conditions, d.GET_CONDITIONS),
        (get_allergies, d.GET_ALLERGIES),
        (get_encounters, d.GET_ENCOUNTERS),
        (check_interaction, d.CHECK_INTERACTION),
    )
    for fn, description in registry:
        server.add_tool(
            fn,
            name=fn.__name__,
            description=description,
            annotations=_ANNOTATIONS,
            structured_output=False,
        )
    return server
