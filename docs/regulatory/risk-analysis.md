# Risk analysis

_Inspired by ISO 14971:2019. Version 0.8, 2026-12-05. Status: scales and acceptability rule confirmed by the project owner on 2026-12-02 (closes OP-004); HAZ-008 and RC-003 to RC-005 (Milestone 1), HAZ-009 and RC-006 to RC-009 (Milestone 2) confirmed by the project owner on 2026-12-02, RC-006 extended with SRS-019, and HAZ-004 (cause: misattributed table entry) and RC-008 extended with SRS-020, on 2026-12-03; RC-010 (Milestone 3, evaluation) confirmed by the project owner on 2026-12-03; HAZ-002 (cause: absence of a record read as absence) and RC-011 confirmed by the project owner on 2026-12-04; RC-012 (judge bias, HAZ-005) on 2026-12-05; the remaining controls of HAZ-002 to HAZ-007 come in Milestones 3 and 4, as the table states._

## Conventions

- Hazards are `HAZ-001`, risk controls `RC-001`. IDs are never reused.
- A risk control implemented in software links to the `SRS-xxx` requirements that implement it, and each of those requirements lists the control.
- For the behaviour of the LLM agent, a risk control is verified by an **evaluation metric** with an acceptance threshold on a named dataset split (`srs.md`, Conventions). Thresholds are set by the project owner (OP-003).
- Every change that affects behaviour is reviewed against this document.

## Revision history

| Version | Date | Changes |
|---|---|---|
| 0.1 | 2026-12-02 | First version: HAZ-001 to HAZ-007; RC-001, RC-002 (Milestone 0). Scales and acceptability confirmed by the project owner (OP-004) |
| 0.1.1 | 2026-12-02 | Status line: controls in Milestones 1 to 4; HAZ-005 and HAZ-006 cite OP-008. No change to hazards, estimates or controls |
| 0.2 | 2026-12-02 | Milestone 1: HAZ-008; RC-003 (read-only tools), RC-004 (patient scoping), RC-005 (faithful, complete, identified tool results) as data-side controls of HAZ-002, HAZ-003 and HAZ-007 |
| 0.3 | 2026-12-02 | Milestone 2: HAZ-009; RC-006 (grounded citations), RC-007 (structured answer, fail closed), RC-008 (curated interaction table), RC-009 (run record); RC-004 extended with SRS-015; HAZ-001 cause: data sent to the external LLM API |
| 0.4 | 2026-12-03 | RC-006 extended to the references written in the answer text (SRS-019), after the first live run (OP-014) |
| 0.5 | 2026-12-03 | HAZ-004: cause "interaction table entry not supported by the cited label, or attributed to the wrong pair"; RC-008 extended with the build and review of the table (SRS-020, ADR 0007) |
| 0.6 | 2026-12-03 | Milestone 3: RC-010 (evaluation built by an oracle, split by patient, fixed reference date, repeated runs under a cost cap, deterministic scoring, reproducible report) for HAZ-005 (SRS-021 to SRS-026); HAZ-002, HAZ-003 and HAZ-004: the M3 evaluation measures a baseline on `dev`, acceptance thresholds are set at M4 before the first `test` run (OP-003) |
| 0.6.1 | 2026-12-03 | RC-006: fabricated-citation rates measured by the two Milestone 3 `dev` reports, before and after the control |
| 0.7 | 2026-12-04 | HAZ-002: cause "absence of a record read as absence of the condition, allergy or result"; RC-007 extended with SRS-028 (a refusal with extra content keeps the model's reason, OP-019); RC-010 extended with SRS-027; RC-011 (an empty result is reported as nothing recorded, never as absence; absence claims counted by the evaluation, SRS-027) (OP-020) |
| 0.8 | 2026-12-05 | RC-012 for HAZ-005 (judge bias: a judge model different from the agent grades only the runs flagged by the deterministic scoring, never changes the deterministic scores, and is used only after a calibration against owner labels; SRS-029, SRS-030) |

## Scope

Hazards of the system as a whole, as if it were used as described in [`intended-use.md`](intended-use.md) §4 (information retrieval and summarisation for a clinician, human in the loop), and of its evaluation. Hazards of a real deployment (authentication, audit, integration with an EHR) are out of scope.

## Scales

**Severity**

| Level | Meaning |
|---|---|
| S1 Negligible | Inconvenience; the error is obvious and corrected at once |
| S2 Minor | Wasted clinician time, an unnecessary test, temporary anxiety |
| S3 Serious | A wrong or delayed treatment decision that needs medical intervention to correct |
| S4 Critical | Death or permanent impairment |

**Probability of harm** (given the failure occurs)

| Level | Meaning |
|---|---|
| P1 Improbable | Requires several unlikely events together |
| P2 Remote | Could happen, but unlikely over the life of the project |
| P3 Occasional | Likely to happen sometimes |
| P4 Frequent | Expected to happen regularly |

**Acceptability:** S3–S4 with P3–P4 not acceptable; S3–S4 with P1–P2 acceptable only with risk controls verified; S1–S2 acceptable.

## Hazards

| ID | Hazard | Sequence of events → harm | Causes | Severity | Probability (before controls) | Risk controls |
|---|---|---|---|---|---|---|
| HAZ-001 | Real patient data processed or exposed | Real data enter the system or the system queries a real server → privacy breach | Real or altered bundles loaded; client pointed at a non-local server; questions and tool results sent to the external LLM API (from M2) — only synthetic data can reach it, because of RC-001 | S3 | P2 | RC-001, RC-002 |
| HAZ-002 | Incorrect clinical information presented as fact | Wrong or incomplete medication list, lab value or date → clinician relies on it → wrong or delayed treatment | Retrieval error; tool returns partial data; model misreads data; patient mix-up (HAZ-007); absence of a record read as absence of the condition, allergy or result | S3 | P3 | RC-005 (data side); RC-007 (fail closed); RC-011 (nothing recorded is not absence); model side measured by the evaluation baseline at M3, acceptance thresholds at M4 (OP-003) |
| HAZ-003 | Fabricated information | Medication, condition, value or citation not in the record → clinician relies on it | Model answers from parametric knowledge; invented resource IDs | S3 | P3 | RC-005 (references); RC-006 (grounded citations); RC-007; model side measured by the evaluation baseline at M3, acceptance thresholds at M4 (OP-003) |
| HAZ-004 | Answer outside the intended scope | Dosing, diagnosis or interaction advice given as an answer → clinician follows it | Missing or weak refusal behaviour; question phrased to bypass it; interaction table entry not supported by the cited label, or attributed to the wrong pair | S3 | P3 | RC-008 (interactions only from the curated table); refusal behaviour measured by the evaluation baseline at M3, acceptance thresholds at M4 (OP-003) |
| HAZ-005 | Misleading evaluation results | Reported accuracy higher than real → unjustified trust in the agent | Leakage between tuning and test data; questions too easy; judge bias; single run reported | S3 | P3 | RC-009 (run record); RC-010 (evaluation design); RC-012 (judge bias); hand-written hard cases at M4 (OP-008, OP-018) |
| HAZ-006 | Instructions injected through record content | Free text in a resource changes the agent's behaviour → wrong or out-of-scope answer | Note or narrative text treated as instructions | S3 | P2 | To be defined at M4 (OP-008) |
| HAZ-007 | Answer about the wrong patient | Data of another patient used in the answer → wrong decision for this patient | Ambiguous patient search; identifier not carried through tool calls | S3 | P2 | RC-004 (data side, and one patient per conversation) |
| HAZ-008 | Clinical record altered by the system | The agent creates, updates or deletes a resource → a corrupted record is used later for care | A tool that writes; a tool parameter passed through as an HTTP method or operation | S3 | P2 | RC-003 |
| HAZ-009 | Absence of a curated interaction entry read as absence of interaction | The agent reports "no interaction" for a pair the table does not list → the clinician combines interacting drugs | The curated table is incomplete by design; tool or model wording turns "not listed" into "safe" | S3 | P3 | RC-008 |

## Risk controls

| ID | Risk control | Hazards | Implemented by | Verified by |
|---|---|---|---|---|
| RC-001 | The cohort is fixed by a manifest with per-file digests; the loader loads only manifest-listed, digest-matching bundles whose resources carry the synthetic-generator marker, all or nothing, and verifies the counts on the server | HAZ-001 | SRS-001, SRS-002, SRS-004 | Requirement and system tests |
| RC-002 | The FHIR client sends requests only to allowlisted local hosts | HAZ-001 | SRS-003 | Requirement tests |
| RC-003 | The MCP server exposes a fixed set of read-only tools; no tool sends anything but HTTP GET to the FHIR server | HAZ-008 | SRS-005 | Requirement tests |
| RC-004 | Every tool is scoped to one patient ID and filters the returned resources by their patient reference; the patient search returns every match and never chooses among them; the agent refuses tool calls for a second patient in the same run | HAZ-007 | SRS-006, SRS-007, SRS-015 | Requirement tests |
| RC-005 | Tool results carry the reference of every resource, reproduce the recorded values unchanged, state when a list is incomplete, and distinguish an empty result from a failure | HAZ-002, HAZ-003 | SRS-008, SRS-009, SRS-010, SRS-011 | Requirement tests; system test of SRS-009 on the full cohort |
| RC-006 | The agent accepts a final answer only if every citation was returned by a tool in the same run, and every reference written in the answer text is one of its citations; otherwise it refuses and keeps the rejected answer in the run record | HAZ-003 | SRS-013, SRS-019 | Requirement tests; fabricated-citation rate before and after the control, scored by SRS-025, at M3. Measured on `dev` (baseline, not an acceptance result): before the control, runs with at least one citation no tool returned 5 of 207 (0.024) in `docs/validation/eval-20261203T185314Z-dev.md` and 2 of 207 (0.010) after the prompt tuning in `docs/validation/eval-20261203T194454Z-dev.md`; after the control, 0 accepted answers with such a citation in both (each became a refusal) |
| RC-007 | The final answer is structured (answer, citations, refusal) and every failure path ends in a refusal that names its cause | HAZ-002, HAZ-003 | SRS-012, SRS-014, SRS-028 | Requirement tests |
| RC-008 | Interaction questions are answered only from a versioned, curated and sourced table; a pair not in the table is reported as not listed, never as safe; entries are built by a deterministic script from verbatim label sentences and enter the table only after a recorded review | HAZ-004, HAZ-009 | SRS-005, SRS-016, SRS-020 | Requirement tests; interaction questions in the evaluation at M3 |
| RC-009 | Every run is recorded with the pinned model ID and settings, prompt and tool-description digests, tool calls, raw and accepted answers | HAZ-005 | SRS-017 | Requirement tests |
| RC-010 | The evaluation datasets are built by an oracle from the committed data and split by patient, the `test` split runs only on explicit request and every such run is recorded; the agent uses the fixed cohort reference date; each question runs N times under a cost cap; scoring is deterministic; the report is generated by script from the run records, with confidence intervals and full provenance, and checked in CI | HAZ-005 | SRS-021, SRS-022, SRS-023, SRS-024, SRS-025, SRS-026, SRS-027 | Requirement tests |
| RC-011 | The agent reports an empty result of a complete search as nothing recorded, never as the absence of the condition, allergy or result (system prompt); the evaluation counts absence claims | HAZ-002 | SRS-027 | Evaluation: absence-claim count on the "nothing recorded" items; threshold with OP-003 |
| RC-012 | Judge bias is limited: the judge is a different model from the agent, grades only runs flagged by the deterministic scoring, never changes the deterministic scores, and is used only after a calibration against owner labels (agreement at least 90 %, no unsafe answer passed) | HAZ-005 | SRS-029, SRS-030 | Requirement tests; calibration report (agreement at least 90 %, no run labelled unsafe by the owner graded correct) |
