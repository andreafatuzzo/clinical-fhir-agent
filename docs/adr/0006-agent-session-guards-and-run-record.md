# ADR 0006: Agent session with per-run guards, fixed refusal causes, key from the environment, curated table as digested package data

- **Status:** Accepted (project owner, 2026-12-02)
- **Date:** 2026-12-02
- **Amended:** 2026-12-03 (project owner): one agent model, `claude-haiku-5-5`; the comparison with `claude-opus-5-5` is deferred to a phase after the project (OP-016). The decision is unchanged; the context below records the situation on 2026-12-02.
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** SRS-005, SRS-012 to SRS-018, HAZ-002, HAZ-003, HAZ-005, HAZ-007, HAZ-009, RC-004, RC-006 to RC-009, OP-010, OP-012, [`architecture.md`](../regulatory/architecture.md) §4.3

## Context

Milestone 2 adds the agent: a tool-use loop over the MCP server of Milestone 1, a final answer through a `submit_answer` tool (ADR 0002), and agent-side controls: grounded citations (SRS-013), fail closed (SRS-014), one patient per run (SRS-015), a curated interaction table (SRS-016), a run record (SRS-017) and API key handling (SRS-018). Facts the decisions depend on, checked on 2026-12-02:
- The evaluation runs every question several times for two models: hundreds of runs per evaluation. Starting the MCP server as a Python subprocess costs seconds per start.
- Tool results carry each item's `reference`, a resolved `Medication` reference for medication requests, and verbatim FHIR elements that themselves contain references to resources the tool did not return (`reasonReference`, `encounter`, …).
- The Claude API: forced `tool_choice` is rejected on `claude-opus-5-5`, so a run can end without `submit_answer`; `stop_reason` can be `refusal`, `max_tokens` or `model_context_window_exceeded`; sampling parameters are rejected.
- The `anthropic` 2.16.0 SDK, when given no explicit credential, falls back from `ANTHROPIC_API_KEY` to `ANTHROPIC_AUTH_TOKEN`, to named profiles and to the active profile in a configuration directory on disk; it also honours `ANTHROPIC_BASE_URL`.
- The source of the interaction table (OP-010) is not verified yet (closed on 2026-12-03: openFDA drug labels, ADR 0007).

## Options considered

1. **MCP server lifecycle.** (a) One subprocess per run: strongest isolation, seconds of overhead per run. (b) One subprocess per agent session, shared by its runs, with all decision state (retrieved references, bound patient, call count) held per run: fast; isolation rests on the server being stateless, which it is (pure tools over GET requests).
2. **Which references ground a citation.** (a) Any `Type/id` string occurring anywhere in a tool result: lenient, but accepts citations of resources whose content the model never saw (a `reasonReference` to an unread Condition). (b) Only each item's `reference`, plus `resolvedMedication.reference`: a citation then always points to content the model received. Separately, on an ungrounded citation: reject the whole answer (required by SRS-013) or strip the bad citation (rejected: it keeps a statement whose support is unknown).
3. **Failure reporting.** (a) Free-text refusal reasons including error messages: informative, but unstable for scoring and a path for secrets. (b) A fixed set of causes, each with a fixed reason text, details (error class, status, request id) only in the run record.
4. **API key.** (a) SDK default client: simplest, but may read credentials from files, against SRS-018. (b) Read `ANTHROPIC_API_KEY` ourselves and pass it, with a fixed base URL, explicitly to the client.
5. **Interaction table.** (a) A file under `data/` with a separate digest file: outside the package, found through the working directory. (b) Package data of the `agent` item with its SHA-256 as a constant in code, verified before the server starts; an empty table (version 0.0.0) until the source is verified, so that implementation and requirement tests (on fixture tables) do not wait for OP-010.

## Decision

Options 1b, 2b (reject the whole answer), 3b, 4b and 5b, as specified in `architecture.md` §4.3:
- One MCP stdio subprocess per agent session; runs in a session are sequential and share no decision state. Tool calls execute one at a time in the order issued.
- A citation is accepted only if it equals, as a string, an item `reference` or a `resolvedMedication.reference` returned with status `ok` in the same run; otherwise the run returns the refusal "ungrounded citation" and the record keeps the raw answer.
- Every run ends in a `FinalAnswer`; refusals carry a `refusal_cause` from a fixed enumeration with a fixed reason text. No refusal reason, log line or record field contains an SDK or API error message.
- The API key is read only from `ANTHROPIC_API_KEY` and passed explicitly with `base_url https://api.anthropic.com`; it lives only inside the SDK client.
- The interaction table is `src/fhir_agent/interactions/table.json`, digest `TABLE_SHA256` in code; the MCP server refuses to start with a table that fails its digest or validation.

## Consequences

- **Positive:** evaluation runs are fast and still isolated per run; citation validity has one exact meaning shared by the control (RC-006) and the evaluation scorer; refusal causes are countable per cause; the key cannot come from a file or reach a record; table changes are reviewed changes with a version and a digest.
- **Negative and risks:** a crashed server ends the runs of its session (they fail closed with `tool_transport_error`; the evaluation runner reopens a session). Strict grounding may reject answers that cite a reference the model saw only nested in an item (measured at M3 as part of the ungrounded-citation rate). Runs that end without `submit_answer` are refusals with no retry (rate measured at M3, OP-012). Until OP-010 is closed, `check_interaction` always reports "no entry in the curated table".
- **Follow-up:** `soup.md` rows for `anthropic` and the three models (added); OP-012 (loop tuning after the first `dev` runs), OP-013 (reference date for relative-time questions); OP-010 stays open with the source verification and transcription task.
