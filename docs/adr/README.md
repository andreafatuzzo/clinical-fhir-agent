# Architecture decision records

Each significant technical decision is recorded as an ADR (template: [`0000-template.md`](0000-template.md)). The tech lead proposes; the project owner accepts. An accepted ADR is never edited in substance: a new ADR supersedes it.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-synthetic-data-and-local-fhir-server.md) | Synthetic data from Synthea, served by a local HAPI FHIR server | Accepted |
| [0002](0002-agent-loop-and-llm-provider.md) | Own agent loop behind an LLM provider interface, structured answers | Accepted |
| [0003](0003-evaluation-design.md) | Evaluation built by an oracle, split by patient, deterministic scoring first | Accepted |
| [0004](0004-traceability-gates.md) | Requirement tagging and traceability gates in CI | Accepted |
| [0005](0005-mcp-tool-layer-and-result-envelope.md) | MCP tools as a pure layer with one result envelope; complete fetch, local count, fixed limit | Accepted |
| [0006](0006-agent-session-guards-and-run-record.md) | Agent session with per-run guards, fixed refusal causes, key from the environment, curated table as digested package data | Accepted |
| [0007](0007-interaction-table-from-openfda-labels.md) | Interaction table built offline from a committed openFDA label snapshot, verbatim sentences, severity as label placement, reviewed entries | Accepted |
| [0008](0008-evaluation-runs-and-lexical-scoring.md) | Evaluation runs and scoring: lexical rules with distractors, refusal for unanswerable questions, self-contained run sets | Accepted; amended 2026-12-04 |
| [0009](0009-llm-judge.md) | LLM judge on flagged runs: replayed tool results, best two of three, calibration before use | Proposed |
