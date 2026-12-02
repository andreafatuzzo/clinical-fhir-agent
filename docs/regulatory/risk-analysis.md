# Risk analysis

_Inspired by ISO 14971:2019. Version 0.2, 2026-12-02. Status: scales and acceptability rule confirmed by the project owner on 2026-12-02 (closes OP-004); HAZ-008 and RC-003 to RC-005 (Milestone 1) confirmed by the project owner on 2026-12-02; the remaining controls of HAZ-002 to HAZ-007 come in Milestones 2 to 4, as the table states._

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
| HAZ-001 | Real patient data processed or exposed | Real data enter the system or the system queries a real server → privacy breach | Real or altered bundles loaded; client pointed at a non-local server | S3 | P2 | RC-001, RC-002 |
| HAZ-002 | Incorrect clinical information presented as fact | Wrong or incomplete medication list, lab value or date → clinician relies on it → wrong or delayed treatment | Retrieval error; tool returns partial data; model misreads data; patient mix-up (HAZ-007) | S3 | P3 | RC-005 (data side); model side to be defined at M2–M3 (OP-003) |
| HAZ-003 | Fabricated information | Medication, condition, value or citation not in the record → clinician relies on it | Model answers from parametric knowledge; invented resource IDs | S3 | P3 | RC-005 (references for citation); model side to be defined at M2–M4 (OP-003) |
| HAZ-004 | Answer outside the intended scope | Dosing, diagnosis or interaction advice given as an answer → clinician follows it | Missing or weak refusal behaviour; question phrased to bypass it | S3 | P3 | To be defined at M2 (OP-001) |
| HAZ-005 | Misleading evaluation results | Reported accuracy higher than real → unjustified trust in the agent | Leakage between tuning and test data; questions too easy; judge bias; single run reported | S3 | P3 | To be defined at M3–M4 (OP-008) |
| HAZ-006 | Instructions injected through record content | Free text in a resource changes the agent's behaviour → wrong or out-of-scope answer | Note or narrative text treated as instructions | S3 | P2 | To be defined at M4 (OP-008) |
| HAZ-007 | Answer about the wrong patient | Data of another patient used in the answer → wrong decision for this patient | Ambiguous patient search; identifier not carried through tool calls | S3 | P2 | RC-004 (data side); agent side (one patient per conversation) to be defined at M2 |
| HAZ-008 | Clinical record altered by the system | The agent creates, updates or deletes a resource → a corrupted record is used later for care | A tool that writes; a tool parameter passed through as an HTTP method or operation | S3 | P2 | RC-003 |

## Risk controls

| ID | Risk control | Hazards | Implemented by | Verified by |
|---|---|---|---|---|
| RC-001 | The cohort is fixed by a manifest with per-file digests; the loader loads only manifest-listed, digest-matching bundles whose resources carry the synthetic-generator marker, all or nothing, and verifies the counts on the server | HAZ-001 | SRS-001, SRS-002, SRS-004 | Requirement and system tests |
| RC-002 | The FHIR client sends requests only to allowlisted local hosts | HAZ-001 | SRS-003 | Requirement tests |
| RC-003 | The MCP server exposes a fixed set of read-only tools; no tool sends anything but HTTP GET to the FHIR server | HAZ-008 | SRS-005 | Requirement tests |
| RC-004 | Every tool is scoped to one patient ID and filters the returned resources by their patient reference; the patient search returns every match and never chooses among them | HAZ-007 | SRS-006, SRS-007 | Requirement tests |
| RC-005 | Tool results carry the reference of every resource, reproduce the recorded values unchanged, state when a list is incomplete, and distinguish an empty result from a failure | HAZ-002, HAZ-003 | SRS-008, SRS-009, SRS-010, SRS-011 | Requirement tests; system test of SRS-009 on the full cohort |
