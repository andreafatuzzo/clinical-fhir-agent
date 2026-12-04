# ADR 0008: Evaluation runs and scoring: lexical rules with distractors, refusal for unanswerable questions, self-contained run sets

- **Status:** Accepted (project owner, 2026-12-03); amendment of decision D accepted by the project owner 2026-12-04 (below)
- **Date:** 2026-12-03
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** SRS-021 to SRS-028, RC-010, RC-011, HAZ-005, HAZ-009, OP-003, OP-011, OP-017, OP-018; [ADR 0003](0003-evaluation-design.md); `architecture.md` §4.4

## Context

ADR 0003 fixed the evaluation approach (oracle, split by patient, deterministic scoring first, N runs, bootstrap). Milestone 3 must make it concrete with three choices that ADR 0003 left open:

1. **How expected values are found in the answer.** The agent's final answer is free text plus a list of citations (SRS-012). SRS-025 requires scoring without a language model, with exact match for values, units and dates and set precision/recall/F1 for lists. Deterministic scoring of free text usually breaks on number formats, date formats, units and paraphrased names.
2. **What a correct answer to an unanswerable question is.** The prompt (rule 5) tells the agent to refuse when the data needed are missing, but an answer such as "no HbA1c is recorded" is also truthful.
3. **Where run records live.** SRS-026 requires the report to be generated from committed run records only. A full `dev` run set is about 1–3 MB of JSON; tuning produces many smaller ones. The owner's USD 5 budget must hold across all of them (SRS-024).

## Options considered

**Value matching.**
- A. *Structured values in the answer:* extend `submit_answer` with typed fields (value, unit, date, reference). Exact scoring, but it changes the product's answer contract (SRS-012) for the sake of the evaluation, and measures fields the clinician does not read instead of the text they do read.
- B. *LLM judge for every answer:* tolerant of paraphrase, but non-deterministic, paid, biased, and against SRS-025.
- C. *Fixed lexical rules on the answer text:* numbers compared as decimals, a closed list of date formats, a closed table of unit spellings, names matched as normalized whole-word phrases derived from the recorded display (or an ingredient name, or the code); list precision measured against **same-patient distractors** (facts of the record that do not answer the question, e.g. stopped medications), longest phrase first with masking. Deterministic and free; paraphrases ("high blood pressure") and rounded values are misses.

**Unanswerable questions.**
- D. *Refusal is the only correct behaviour.* Consistent with prompt rule 5; measurable; fail closed.
- E. *Accept an answer without citations that states the data are absent.* Closer to clinical use, but an uncited negative statement cannot be told from a fabricated one by a deterministic rule.

**Run records.**
- F. *Commit every run set.* Complete, but tens of MB of mostly tuning noise in a public repository.
- G. *Commit only reports.* Small, but the report could not be regenerated (violates SRS-026).
- H. *Self-contained run sets* (`meta.json`, the selected items verbatim, records) committed only when they back a report; tuning run sets kept local; every run set's spending and start/end recorded in a committed append-only ledger.

## Decision

- **C** for value matching, with the rules of `architecture.md` §4.4.8 versioned as `SCORING_VERSION`. Recorded values are compared exactly (as decimals): this refines ADR 0003's "numeric tolerance" in line with SRS-025, because the tools return recorded values and the prompt requires them as recorded. The report lists missed terms per item so that systematic paraphrase misses are visible (OP-017).
- **D** for unanswerable questions, with a diagnostic count of uncited missed refusals in the report, to revisit at M4 with data.
- **H** for run records: `evals/runs/<run_set_id>/` for reported run sets, `runs/eval/` (git-ignored) for tuning; `evals/ledger.jsonl` is the budget record and the source of the run history, including every `test` run (SRS-022).

## Consequences

- **Positive:** scores are reproducible from committed files with no network and no model; a report can always be regenerated; the budget holds across invocations; the `test` history cannot omit a run that started.
- **Negative and risks:** lexical rules undercount correct paraphrased answers (accuracy reported lower than real; the safe direction for HAZ-005) and can miss an invented fact that is neither expected nor a distractor (covered in part by the fabricated-citation count); the safe-claim phrase list can flag false positives, so flagged runs are listed for review. Refusing on absent data may be judged over-cautious by clinicians. A lost local ledger line would undercount spending: the ledger is flushed per question and committed with each step.
- **Follow-up:** OP-017 (scoring rules review after the baseline), OP-018 (dataset coverage); thresholds at M4 (OP-003).

## Amendment (2026-12-04, accepted)

- **Decision D amended** (project owner decision on OP-020, 2026-12-04; design in `architecture.md` §4.5): a question about data that a complete search of the record does not find (`unanswerable.no_allergy_record`, `unanswerable.observation_not_recorded`) expects an answer that nothing matching is recorded, with no absence claim; a refusal is an over-refusal (SRS-027, RC-011, scoring version 4, dataset 2.0.0). A question the tools cannot answer (`unanswerable.immunization`: no tool returns Immunization) still expects a refusal. The objection to option E (an uncited negative statement cannot be told from a fabricated one) is answered by scoring the statement as a statement about the record and counting absence claims as a separate, listed metric. Milestone 3 reports keep their dataset 1.0.0 expectations.
