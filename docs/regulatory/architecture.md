# Software architecture

_Inspired by IEC 62304 §5.3–5.4. Version 0.1, 2026-12-02. Status: general architecture accepted by the project owner on 2026-12-02 (ADRs 0001–0004); detailed design added per milestone._

## 1. Overview

```
 Synthea (pinned version + seed) ── generated once
        ▼
 data/bundles/*.json + manifest  (committed, synthetic only)
        ▼  loader: digest + synthetic-marker check, all or nothing, count verification
 HAPI FHIR R4 server (Docker, localhost only)
        ▲  REST (allowlisted hosts only)
 fhir_agent.fhir      FHIR client and typed results
 fhir_agent.mcp       MCP server: read-only, domain-specific tools returning resource IDs
        ▲  MCP (stdio)
 fhir_agent.agent     tool-use loop + LLMProvider interface
                      → structured answer {answer, citations[], refused, refusal_reason}
        ▲
 fhir_agent_eval      oracle → golden datasets (dev/test by patient) → runner → scorers → report
```

## 2. Software items

| Item | Location | Content | Implemented by / verified by (`sdp.md` §3.1) |
|---|---|---|---|
| `data` | `data/`, `src/fhir_agent/fhir/loader.py` | Cohort generation script, manifest, loader | Developer / evaluation engineer |
| `agent` | `src/fhir_agent/` | FHIR client, MCP server and tools, agent loop, LLM providers, prompts | Developer / evaluation engineer |
| `eval` | `src/fhir_agent_eval/`, `evals/` | Oracle, datasets, runner, scorers, statistics, reports | Evaluation engineer / developer |

The loader belongs to the `data` item but lives in the `fhir_agent` package because it shares the FHIR client.

## 3. Key design decisions

- Synthetic data only, from a pinned generator, served by a local FHIR server: [ADR 0001](../adr/0001-synthetic-data-and-local-fhir-server.md).
- Own agent loop behind an `LLMProvider` interface; structured final answer: [ADR 0002](../adr/0002-agent-loop-and-llm-provider.md).
- Evaluation built by an oracle over the data, split by patient, deterministic scoring first: [ADR 0003](../adr/0003-evaluation-design.md).
- Traceability gates in CI: [ADR 0004](../adr/0004-traceability-gates.md).

## 4. Detailed design

Added per milestone, one section per requirement, before implementation. Milestone 0: to be written after the owner confirms SRS-001 to SRS-004.
