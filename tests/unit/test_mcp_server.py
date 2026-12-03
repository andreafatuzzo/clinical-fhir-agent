"""Unit tests of build_server through an in-process MCP client."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import anyio
import pytest
from mcp import Client

from fhir_agent.fhir.client import SearchResult
from fhir_agent.mcp_server.__main__ import main
from fhir_agent.mcp_server.server import TOOL_NAMES, build_server

PATIENT = {"resourceType": "Patient", "id": "p1", "gender": "male"}


class Reader:
    def __init__(self, fail: Exception | None = None) -> None:
        self.calls: list[tuple[str, list[tuple[str, str]]]] = []
        self.fail = fail

    def search(self, resource_type: str, params: Sequence[tuple[str, str]]) -> SearchResult:
        self.calls.append((resource_type, list(params)))
        if self.fail is not None:
            raise self.fail
        matches = [PATIENT] if resource_type == "Patient" else []
        return SearchResult(resource_type, tuple(matches), (), 1)


def _call(reader: Reader, name: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    async def go() -> tuple[bool, dict[str, Any]]:
        async with Client(build_server(reader)) as client:
            result = await client.call_tool(name, args)
            text = result.content[0].text  # type: ignore[union-attr]
            return bool(result.is_error), json.loads(text)

    return anyio.run(go)


def test_registered_tools_and_annotations() -> None:
    async def go() -> Any:
        async with Client(build_server(Reader())) as client:
            return (await client.list_tools()).tools

    tools = anyio.run(go)
    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.description


def test_ok_call() -> None:
    is_error, body = _call(Reader(), "get_allergies", {"patient_id": "p1"})
    assert not is_error and body["status"] == "ok" and body["complete"] is True


def test_error_flag_follows_status() -> None:
    is_error, body = _call(Reader(), "get_allergies", {"patient_id": "  "})
    assert is_error and body["error"]["cause"] == "invalid_argument"


def test_missing_patient_id_rejected_without_request() -> None:
    reader = Reader()
    is_error, _ = _call_raw(reader, "get_allergies", {})
    assert is_error and reader.calls == []


def test_enum_rejected_by_schema() -> None:
    reader = Reader()
    is_error, _ = _call_raw(reader, "get_conditions", {"patient_id": "p1", "clinical_status": "x"})
    assert is_error and reader.calls == []


def _call_raw(reader: Reader, name: str, args: dict[str, Any]) -> tuple[bool, str]:
    async def go() -> tuple[bool, str]:
        async with Client(build_server(reader)) as client:
            result = await client.call_tool(name, args)
            return bool(result.is_error), str(result.content)

    return anyio.run(go)


def test_unexpected_exception_becomes_internal_error() -> None:
    is_error, body = _call(Reader(fail=RuntimeError("bug")), "get_allergies", {"patient_id": "p1"})
    assert is_error and body["error"]["cause"] == "internal_error"
    assert body["items"] == [] and body["total"] is None


def test_main_usage_and_host_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert main(["--bogus"]) == 2
    monkeypatch.setenv("FHIR_BASE_URL", "https://hapi.fhir.org/baseR4")
    assert main([]) == 4
