# Open points

_Single register of pending decisions, deferred work and known gaps. Status: living document._

## Conventions

- IDs `OP-001`, `OP-002`, … are never reused or renumbered.
- **Refs** names the items concerned by ID (`SRS-xxx`, `HAZ-xxx`, `RC-xxx`), or a document and section when no ID exists. `scripts/traceability.py` lists the open points of each requirement and fails if an open point cites an undefined ID.
- A placeholder in a document ("to be defined") cites the open point that tracks it.
- **Target** is the milestone by which the point must be closed (`milestones.md`).
- Closing: set **Status** to `Closed`, move the row to [Closed](#closed) with the resolution. Rows are never deleted.

## Open

| ID | Open point | Refs | Opened | Target | Status |
|---|---|---|---|---|---|
| OP-001 | Drug–drug interaction questions: answer from a small curated table with a cited public source, or declare them out of scope and require a refusal. Synthea data contain no interaction information, so an unsourced answer is a fabrication. | HAZ-004, HAZ-003, intended-use.md §3 | 2026-12-02 | M2 | Open |
| OP-002 | Exact model IDs and settings (temperature, max tokens) of the agent and of the LLM judge; the judge should not be the same model as the agent. | soup.md, HAZ-005 | 2026-12-02 | M2 | Open |
| OP-003 | Acceptance thresholds of the evaluation metrics that verify the risk controls of HAZ-002 and HAZ-003 (accuracy per category, fabricated-citation rate, unsupported-entity rate, refusal recall and over-refusal rate), and the dataset split and number of runs they apply to. | HAZ-002, HAZ-003 | 2026-12-02 | M3 | Open |
| OP-004 | Confirm the severity and probability scales and the acceptability rule of the risk analysis. | risk-analysis.md §Scales | 2026-12-02 | M0 | Open |
| OP-005 | Cohort size and generator configuration (number of patients, modules, reference date, seed); about 50 patients proposed. | SRS-001 | 2026-12-02 | M0 | Open |
| OP-006 | Confirm the intended use and the assumed software safety class B. | intended-use.md §4 | 2026-12-02 | M0 | Open |

## Closed

| ID | Open point | Refs | Opened | Target | Status | Resolution |
|---|---|---|---|---|---|---|
