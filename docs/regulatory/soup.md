# SOUP list (Software Of Unknown Provenance)

_Inspired by IEC 62304 §8.1.2. Every new runtime dependency, external service or LLM model is added here in the same change that introduces it. The review of known anomalies of every item is open point OP-007 (before the Milestone 5 release)._

## Runtime dependencies

| Name | Item | Version constraint | Version reviewed | Purpose | Known anomalies reviewed |
|---|---|---|---|---|---|
| Python (CPython) | all | 3.12 (`.python-version`; `requires-python = ">=3.12"`) | — | Interpreter and standard library | Not yet reviewed |
| httpx | data | `>=0.27` (resolved in `uv.lock`) | — | HTTP client of the FHIR client | Not yet reviewed |
| mcp (official MCP Python SDK) | agent | `>=2.3,<3` (2.3.0 resolved in `uv.lock`) | — | MCP server of the tools (`MCPServer`, stdio transport); MCP client of the agent from M2 (`architecture.md` §4.2.10) | Not yet reviewed |
| pydantic | agent | `>=2.12` (2.14.4 resolved in `uv.lock`; also required by `mcp`) | — | Parameter descriptions and validation of the tool signatures | Not yet reviewed |
| anthropic (official Claude API Python SDK) | agent | `>=2.16,<3` (2.16.0 resolved in `uv.lock`) | — | Client of the Claude API in `AnthropicProvider`: key passed explicitly from `ANTHROPIC_API_KEY`, fixed base URL, tracing off (`architecture.md` §4.3.5, §4.3.12). Licence Apache-2.0; adds `jiter` 0.19.0, `docstring-parser` 0.18.0, `sniffio` 1.3.1 (`httpx2`, `anyio`, `pydantic` already present) | Not yet reviewed. Noted 2026-12-02: deep module paths fail to import on Windows without long-path support when the environment lives under a long directory path |

The exact resolved versions are in `uv.lock`. Dev-only tools (pytest, ruff, mypy) are not SOUP. Transitive runtime packages brought by `mcp` (among them `mcp-types`, `anyio`, `pydantic-core`, `jsonschema`, `httpx2`, `starlette`, `uvicorn`, `cryptography`) are listed in `architecture.md` §4.2.10 and reviewed with their parent under OP-007.

## LLM models

A model is SOUP: its behaviour is not specified by its supplier in a verifiable way and can change between versions. Each row names the exact model ID (never a moving alias) and the settings that affect output. Changing a row invalidates comparisons with earlier evaluation reports.

| Model ID | Provider | Used by | Settings | Version reviewed | Known limitations reviewed |
|---|---|---|---|---|---|
| `claude-haiku-5-5` | Anthropic (Claude API) | Agent (M2); the only agent model (OP-002, amended 2026-12-03) | effort `medium`; `max_tokens` 16,000; tool-call cap 12; request timeout 300 s, 2 SDK retries; `tool_choice` auto, `strict` on `submit_answer`; automatic prompt caching; thinking adaptive (cannot be disabled; parameter not sent); no sampling parameters (rejected by the API). Recorded in every run record (`architecture.md` §4.3.4) Prompts limited to 100K tokens (OP-012) | — | Not yet reviewed |
| `claude-sonnet-5-5` | Anthropic (Claude API) | LLM judge of the evaluation (M4, SRS-029, SRS-030), different from the agent model (OP-002); grades only the runs flagged by the deterministic scoring | Proposed (`architecture.md` §4.6.5, awaiting approval): effort `medium`; `max_tokens` 8,000; request timeout 300 s, 2 SDK retries; one strict tool `submit_verdict`, `tool_choice` auto; automatic prompt caching; thinking adaptive (parameter not sent); no sampling parameters (rejected by the API); up to three judgments per run (best two of three); tool results at most 40,000 characters per case. Recorded in every judge pass with the judge prompt digest | — | Not yet reviewed |

## Tools and services used to produce or serve the data

| Name | Version | Purpose | Notes |
|---|---|---|---|
| Synthea | v4.0.0 (`synthea-with-dependencies.jar` of the GitHub release; SHA-256 `ed43c20ad40ba5c3bc724503a5af032715fe3c491620b766148e7c2361e6ecc1`) | Generates the synthetic cohort | Run once; output committed with its manifest (SRS-001) |
| Curated drug–drug interaction table (`src/fhir_agent/interactions/table.json`) | `table_version` and SHA-256 `TABLE_SHA256` in code (version 1.0.0, 15 entries, built 2026-12-03) | Source of `check_interaction` (SRS-016) | Version 1.0.0 built from the openFDA snapshot of 2026-12-03 and reviewed by the project owner (extraction fidelity only, not clinically reviewed; OP-015 closed). Accepted (`architecture.md` §4.3.11, ADR 0007): built by `scripts/build_interaction_table.py` from the committed openFDA label snapshot and `data/interactions/review.json`; every entry quotes label sentences verbatim and cites the label's set ID, version and section; checked in CI with `build --check` |
| openFDA drug label endpoint (U.S. FDA), `https://api.fda.gov/drug/label.json` | Query date, `meta.last_updated` of the response, and each label's `set_id`, `version` and `effective_time`, recorded in `data/interactions/labels/` | Source of the interaction table text (OP-015) | Accepted (ADR 0007). Used only by `build_interaction_table.py fetch`, never at run time or in CI. Data public domain, CC0 1.0 (https://open.fda.gov/license/); terms https://open.fda.gov/terms/. Supplier disclaimer: "Do not rely on openFDA to make decisions regarding medical care … you should assume all results are unvalidated." Known limits seen on 2026-12-03: only the current label version is served; many repackager labels per drug; some cohort RxCUIs have no label; sections repeat the Highlights and flatten tables |
| HAPI FHIR JPA server | `hapiproject/hapi:v8.12.0-2@sha256:0ff86aac4c7bd13a1ee226444a70263bb46ed1c28ef543c30a44f865b80ca04e` | Local FHIR R4 server for development, tests and evaluation | Docker image; bound to localhost only. Configuration relevant to risk: `hapi.fhir.enforce_referential_integrity_on_write: true` (image default false), so a dangling reference fails the load (RC-001); `hapi.fhir.client_id_strategy` set to accept the cohort's UUIDs |
