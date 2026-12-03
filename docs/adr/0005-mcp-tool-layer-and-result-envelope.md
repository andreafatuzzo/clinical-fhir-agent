# ADR 0005: MCP tools as a pure layer with one result envelope; complete fetch, local count, fixed limit

- **Status:** Accepted (project owner, 2026-12-02)
- **Date:** 2026-12-02
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** SRS-005 to SRS-011, HAZ-002, HAZ-003, HAZ-007, HAZ-008, RC-003 to RC-005, OP-009, [`architecture.md`](../regulatory/architecture.md) §4.2

## Context

Milestone 1 exposes seven read-only tools over MCP (SRS-005). Three design questions shape every tool and the evaluation built on them:

1. **Where the tool logic lives.** The official MCP Python SDK (`mcp` 2.x, class `MCPServer`, formerly `FastMCP`) derives the input schema from a function signature and runs the function. Requirement tests must exercise the tools against a fake FHIR server without a network, and the M2 agent must see the tools exactly as the evaluation does.
2. **How a result says what it contains.** SRS-010 forbids a partial list without the total and an "incomplete" statement; SRS-011 forbids an empty result on a failure; SRS-008 requires a reference on every item. The model reads the result as text, so the contract must be explicit in it.
3. **How the total is obtained.** HAPI FHIR does not always return `Bundle.total` on a search page (it is computed asynchronously for large searches unless `_total=accurate` is requested), and the count the server reports is of the resources it matched, before the patient check of SRS-006. Patients in the cohort have up to 2,614 observations, 248 medication requests, 130 encounters and 113 conditions (counted from `data/bundles/` on 2026-12-02).

## Options considered

**Layering**
- **A1. Tool functions decorated directly on the MCP server.** Least code; tests must go through the SDK for every case, and the logic is tied to one SDK major version (the 1.x → 2.x rename of `FastMCP` shows the risk).
- **A2. Pure tools layer + thin MCP registration.** Tool functions take a read-only FHIR interface and return a typed result; the MCP module only registers them, serializes the result and maps unexpected exceptions. One more module; logic testable without MCP, SDK change confined to one file.

**Result format**
- **B1. Plain JSON list of items; failures as MCP `isError` with free text.** Simple; completeness and the empty/failure distinction are implicit, which is what SRS-010/011 forbid.
- **B2. One JSON envelope for every tool** (`status`, `items`, `total`, `returned`, `complete`, `limit`, `error.cause`), also flagged with MCP `isError` on failure. Slightly more tokens per call; every property required by SRS-008/010/011 is a field a test and a scorer can check.

**Total and truncation**
- **C1. First page only with `_total=accurate`, server-side sort.** One or two requests; the total depends on a server setting and counts resources before the patient check, so it can disagree with the items.
- **C2. Fetch every page (`next` links), check the patient of each resource, count, sort and cut locally to a fixed limit per tool, with filters to narrow.** Exact total consistent with the items returned, independent of server total modes, deterministic order; more requests for large lists (about 14 pages of 200 for the largest observation list) and a hard ceiling is needed.
- **C3. No limit.** Never incomplete; a patient's full observation list (≈1 MB of JSON) does not fit a model context, so the result would be cut elsewhere, silently.

## Decision

**A2 + B2 + C2.**
- Tool logic lives in `fhir_agent.tools` and depends only on the `FhirReader` protocol, which offers a GET-only `search`; the MCP layer `fhir_agent.mcp_server` registers exactly the seven tools on `MCPServer` and returns the envelope as one JSON text block, with `isError` set when `status` is `error`.
- Every tool returns the envelope of `architecture.md` §4.2.4. `complete` is true only when `status` is `ok` and `returned == total`. An error result never carries items.
- A search follows every `next` link up to a ceiling of 5,000 matching resources (an error `too_many_matches` above it, never a partial list); the total is the number of resources that passed the patient check; items are sorted locally (most recent first, then by reference) and cut to the tool's limit (50 for the list tools). Filters (code, category, status, date range) let the model narrow a list instead of reading a cut one.

## Consequences

- **Positive:** SRS-005 holds by construction (the tools cannot reach a method that sends anything but GET); SRS-010/011 are visible fields, scored deterministically at M3; the same envelope is seen by the requirement tests, the agent and the evaluation; an SDK upgrade touches one module.
- **Negative and risks:** more HTTP requests for large lists (local server, acceptable; measured in the SRS-009 system test run time); a fixed limit can still block questions that need a long list in full: tracked as OP-009 and measured at M3 (answers on incomplete results); the envelope wording is part of the prompt surface and must be frozen and hashed with the prompts (M3).
- **Follow-up:** `architecture.md` §4.2; `soup.md` rows for `mcp` and `pydantic`; OP-009.
