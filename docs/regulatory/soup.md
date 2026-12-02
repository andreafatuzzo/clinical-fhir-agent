# SOUP list (Software Of Unknown Provenance)

_Inspired by IEC 62304 §8.1.2. Every new runtime dependency, external service or LLM model is added here in the same change that introduces it. The review of known anomalies of every item is open point OP-007 (before the Milestone 5 release)._

## Runtime dependencies

| Name | Item | Version constraint | Version reviewed | Purpose | Known anomalies reviewed |
|---|---|---|---|---|---|
| Python (CPython) | all | 3.12 (`.python-version`; `requires-python = ">=3.12"`) | — | Interpreter and standard library | Not yet reviewed |
| httpx | data | `>=0.27` (resolved in `uv.lock`) | — | HTTP client of the FHIR client | Not yet reviewed |
| mcp (official MCP Python SDK) — _Proposed (M1)_ | agent | `>=2.3,<3` (2.3.0 resolved on 2026-12-02) | — | MCP server of the tools (`MCPServer`, stdio transport); MCP client of the agent from M2 (`architecture.md` §4.2.10) | Not yet reviewed |
| pydantic — _Proposed (M1)_ | agent | `>=2.12` (2.14.4 resolved on 2026-12-02; already required by `mcp`) | — | Parameter descriptions and validation of the tool signatures | Not yet reviewed |

The exact resolved versions are in `uv.lock`. Dev-only tools (pytest, ruff, mypy) are not SOUP. Rows marked _Proposed_ are designed but not yet added to `pyproject.toml`; the mark is removed in the change that adds the dependency. Transitive runtime packages brought by `mcp` (among them `mcp-types`, `anyio`, `pydantic-core`, `jsonschema`, `httpx2`, `starlette`, `uvicorn`, `cryptography`) are listed in `architecture.md` §4.2.10 and reviewed with their parent under OP-007.

## LLM models

A model is SOUP: its behaviour is not specified by its supplier in a verifiable way and can change between versions. Each row names the exact model ID (never a moving alias) and the settings that affect output. Changing a row invalidates comparisons with earlier evaluation reports.

| Model ID | Provider | Used by | Settings | Version reviewed | Known limitations reviewed |
|---|---|---|---|---|---|
| To be chosen (OP-002) | | | | | |

## Tools and services used to produce or serve the data

| Name | Version | Purpose | Notes |
|---|---|---|---|
| Synthea | v4.0.0 (`synthea-with-dependencies.jar` of the GitHub release; SHA-256 `ed43c20ad40ba5c3bc724503a5af032715fe3c491620b766148e7c2361e6ecc1`) | Generates the synthetic cohort | Run once; output committed with its manifest (SRS-001) |
| HAPI FHIR JPA server | `hapiproject/hapi:v8.12.0-2@sha256:0ff86aac4c7bd13a1ee226444a70263bb46ed1c28ef543c30a44f865b80ca04e` | Local FHIR R4 server for development, tests and evaluation | Docker image; bound to localhost only. Configuration relevant to risk: `hapi.fhir.enforce_referential_integrity_on_write: true` (image default false), so a dangling reference fails the load (RC-001); `hapi.fhir.client_id_strategy` set to accept the cohort's UUIDs |
