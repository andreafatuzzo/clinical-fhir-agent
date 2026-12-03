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
| OP-003 | Acceptance thresholds of the evaluation metrics that verify the risk controls of HAZ-002 and HAZ-003 (accuracy per category, fabricated-citation rate, unsupported-entity rate, refusal recall and over-refusal rate), and the dataset split and number of runs they apply to. | HAZ-002, HAZ-003 | 2026-12-02 | M3 | Open |
| OP-007 | Review the known anomalies of every SOUP item (Python, httpx, Synthea, HAPI FHIR, the MCP SDK `mcp` and `pydantic`, the LLM SDK `anthropic` (with `jiter`, `docstring-parser`, `sniffio`; long-path import anomaly on Windows recorded in its row), their transitive runtime packages, and the models `claude-opus-5-5`, `claude-haiku-5-5`, `claude-sonnet-5-5`) against the versions in use, and record the result in soup.md. | soup.md | 2026-12-02 | M5 | Open |
| OP-008 | Define the risk controls of HAZ-005 (misleading evaluation results) and HAZ-006 (instructions injected through record content), with the evaluation metrics that verify them. | HAZ-005, HAZ-006 | 2026-12-02 | M4 | Open |
| OP-009 | Tool list limits: list tools return at most 50 items (most recent first) with the total and a filter hint, and have no offset parameter. Decide from the M3 evaluation whether questions fail because of incomplete lists, and if so add an `offset` parameter or change the limits (a change of the tool surface, so of the prompt hash). | SRS-010, HAZ-002, ADR 0005 | 2026-12-02 | M3 | Open |
| OP-010 | Source of the curated interaction table: public, citable, licence allowing redistribution of the extract; coverage of the pairs present in the cohort's medications. | SRS-016, RC-008, HAZ-009, architecture.md §4.3.11 | 2026-12-02 | M2 | Open |
| OP-011 | Cost of one evaluation run per model and the evaluation budget; size of the dev subsets used while tuning prompts. | HAZ-005, soup.md | 2026-12-02 | M3 | Open |
| OP-012 | Agent loop tuning from the first `dev` runs of Milestone 3: whether to add one reminder turn when the model ends without `submit_answer` (today a `no_final_answer` refusal), whether to declare the MCP tool schemas `strict`, whether to disable parallel tool calls, and whether `claude-haiku-5-5` needs a lower tool-call cap or smaller results because of its 100K-token prompt limit (`context_window` refusals). Each change alters the request settings or the tools digest, so it is made before the `test` split is run. | SRS-014, ADR 0006, architecture.md §4.3.4, §4.3.8 | 2026-12-02 | M3 | Open |
| OP-013 | Reference date for relative-time questions ("in the last year"): for reproducibility the agent receives no current date. Decide whether evaluation questions always state absolute dates or an explicit as-of date, or whether the agent receives a fixed as-of date (which would become part of the prompt digest). | HAZ-002, SRS-017, architecture.md §4.3.13 | 2026-12-02 | M3 | Open |
| OP-014 | First live run of the agent against the Claude API with both models (`claude-opus-5-5`, `claude-haiku-5-5`): confirm the request settings (effort, `strict` on `submit_answer`, prompt caching, thinking blocks sent back) and the run record on real responses. Until then the agent is verified only with the scripted provider and a stubbed SDK transport. | SRS-012, SRS-017, soup.md | 2026-12-03 | M2 | Open |

## Closed

| ID | Open point | Refs | Opened | Target | Status | Resolution |
|---|---|---|---|---|---|---|
| OP-001 | Drug–drug interaction questions: answer from a small curated table with a cited public source, or declare them out of scope and require a refusal. Synthea data contain no interaction information, so an unsourced answer is a fabrication. | HAZ-004, HAZ-003, intended-use.md §3 | 2026-12-02 | M2 | Closed | Decided by the project owner on 2026-12-02: a curated table with a cited public source, exposed as the tool `check_interaction` (SRS-005 revised, SRS-016, RC-008, HAZ-009). Choice of source: OP-010. |
| OP-002 | Exact model IDs and settings (temperature, max tokens) of the agent and of the LLM judge; the judge should not be the same model as the agent. | soup.md, HAZ-005 | 2026-12-02 | M2 | Closed | Decided by the project owner on 2026-12-02: two agent models compared, `claude-opus-5-5` (reference) and `claude-haiku-5-5`; LLM judge `claude-sonnet-5-5`, different from both. Current models accept no sampling parameters (temperature), so run-to-run variance is measured over N runs; effort and token limits are set in the design and recorded in soup.md and in every run record (SRS-017). |
| OP-004 | Confirm the severity and probability scales and the acceptability rule of the risk analysis. | risk-analysis.md §Scales | 2026-12-02 | M0 | Closed | Scales and acceptability rule of risk-analysis.md v0.1 confirmed by the project owner on 2026-12-02 |
| OP-005 | Cohort size and generator configuration. Decided by the project owner on 2026-12-02: 50 living patients, Synthea v4.0.0, fixed seed and reference date, FHIR R4 transaction bundles only, administrative and billing resources excluded to keep the committed bundles small. | SRS-001 | 2026-12-02 | M0 | Closed | Cohort of 50 living patients generated with Synthea v4.0.0 (seed 20261202, reference date 2026-12-01, one generator thread) and committed with its manifest in `data/bundles/`; configuration in `data/synthea/cohort.json` (architecture §4.1.2) |
| OP-006 | Confirm the intended use and the assumed software safety class B. | intended-use.md §4 | 2026-12-02 | M0 | Closed | Intended use and the assumed software safety class B confirmed by the project owner on 2026-12-02 (intended-use.md v0.1) |
