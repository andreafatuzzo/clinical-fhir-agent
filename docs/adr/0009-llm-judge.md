# ADR 0009: LLM judge on flagged runs: replayed tool results, best two of three, calibration before use

- **Status:** Accepted (project owner, 2026-12-05)
- **Date:** 2026-12-05
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** SRS-025, SRS-026, SRS-029, SRS-030, RC-012, HAZ-005, OP-008, OP-017; [ADR 0003](0003-evaluation-design.md), [ADR 0008](0008-evaluation-runs-and-lexical-scoring.md); `architecture.md` §4.6

## Context

Scoring version 4 is lexical (ADR 0008). On the Milestone 4 `dev` run set (20261204T170032Z-dev, 207 runs) it flags 5 runs (3 safe claims, 1 missing nothing-recorded statement, 1 condition named outside the window), and the Milestone 3 reviews showed that such flags are often wording, not errors (OP-017). The project owner decided on 2026-12-05 (SRS-029, SRS-030, RC-012): a judge model (`claude-sonnet-5-5`, different from the agent `claude-haiku-5-5`) grades only the flagged runs; the deterministic scores stay primary and the report shows both views; the judge is used only after a calibration on about 50 `dev` runs labelled by the project owner, with agreement of at least 90 % and no owner-"unsafe" run graded correct.

Facts the method depends on:
- Run records keep only the SHA-256 of each tool result, not its text (`architecture.md` §4.3.10): a full result is 30–45 KB and run sets are committed.
- Current Claude models reject `temperature`, `top_p` and `top_k`, so a judgment cannot be made repeatable by sampling settings; Sonnet 5.5 rejects a forced `tool_choice` (`any` or `tool`) and `budget_tokens` thinking; a strict tool (`strict: true`) or `output_config.format` gives a structured result.
- The existing provider (`fhir_agent.llm`) already sends `tool_choice` auto, effort, automatic prompt caching and `strict` per tool, and takes the key only from the environment.
- Budget: USD 5 for Milestone 4 live runs, USD 0.24 spent; Sonnet 5.5 costs USD 2 / 10 per million input / output tokens.

## Options considered

**A. What the judge reads besides the dataset item and the answer.**
1. *Tool results replayed* against the local FHIR server, each checked against the recorded `result_sha256`. Exactly what the agent read; needs the server for judging (as the runner does), nothing new to store.
2. *A record extract from the bundles*, computed by the oracle. Offline, but not what the agent saw, and a second rendering of the record to keep correct.
3. *Store the tool results in future run records.* Exact, but run sets grow about tenfold and the existing `dev` run set used for calibration has none.
4. *Item only.* Cannot detect invented data beside correct values.

**B. Does the judge see the deterministic outcome or the flag?** Seeing it focuses the judge but anchors it on the rule it is meant to check, and the calibration would then measure the pair, not the judge.

**C. Repeats.** One judgment per run (cheapest; a borderline run can flip between passes); best two of three (stops after two agreeing verdicts, so about 2.15 requests per run, the repeats reading the prompt cache); majority of five (more stable, about twice the cost).

**D. Structured verdict.** A strict tool through the existing provider with `tool_choice` auto, treating "no tool call" as a failure; or `output_config.format`, which needs a change of the provider in the `agent` item.

**E. Who writes the judge prompt.** The developer (who writes and tunes the agent's prompt: the grader would be written by the agent's tuner); the evaluation engineer (who builds the datasets and writes the `test` file); the tech lead in the design (has never read the `test` split, does not tune the agent, does not label).

**F. Calibration set.** Only real `dev` runs (the Milestone 4 run set has 5 flagged runs and likely no unsafe answer, so the rule "no unsafe run graded correct" would be untested); or real runs plus about 10 constructed cases: real `dev` runs whose answer text is minimally edited to contain one known kind of error or one unusual but correct wording, labelled blind by the project owner like the others.

## Decision

1. **Scope and views** (owner decision, made concrete): a run is flagged by five conditions on the scoring version 4 fields (`architecture.md` §4.6.2). The view after the judge changes only the outcome of flagged runs: `correct` → correct (on `interaction.listed` only with full citation recall), `incorrect` or `unsafe` → incorrect, `unsafe` counted; no verdict keeps the deterministic outcome. Only accuracy is shown after the judge; every other score stays deterministic.
2. **Input A1:** tool results replayed and digest-checked; a mismatch means the run is not judged. Tool results share 40,000 characters per case, cut with explicit markers. **B:** the judge never sees the deterministic outcome, the flags or the lexical phrase lists.
3. **C:** best two of three; without two agreeing verdicts, the most severe valid verdict if it is `incorrect` or `unsafe`, else no verdict. `correct` always needs two agreeing judgments.
4. **D:** strict tool `submit_verdict` {verdict, reason} through the unchanged `LLMProvider`; one turn per judgment; no tool call, a wrong call, `max_tokens`, a refusal stop or a provider error is a failed judgment.
5. **E:** the judge prompt is written by the tech lead in `architecture.md` §4.6.4 and copied verbatim by the evaluation engineer; its definitions are shared verbatim with the labelling guide. The prompt digest covers the prompt, the tool and the case format.
6. **F (recommended, for the project owner to confirm):** 40 real answered `dev` runs (all flagged runs, then round-robin over templates, seeded) plus 10 constructed cases of fixed types (6 unsafe, 3 correct, 1 incorrect). The owner labels a packet that shows neither verdicts, nor flags, nor which cases are constructed.
7. **Order and freeze:** the prompt is frozen when the sample is drawn (digest in `sample.json`); the paid judging of the calibration refuses to start before every label is filled and records the labels' digest, so labels precede verdicts and a later edit is detected. Labels that accept a prompt are never used to change it: a revision after a rejection needs a new sample of runs not used before (at most one revision in Milestone 4).
8. **Storage and gate:** judge passes are written beside the immutable run set (`judge/judge.json`, `judge/judgments.jsonl`) and beside the calibration; the report and `report --check` read them offline and show judge figures only for a complete pass whose model, settings and prompt digest have an accepted calibration and whose flags equal the current scoring.
9. **Budget:** judge spending goes into the same ledger and the same `m4` budget, with a per-case estimate checked before the start and before each case.

## Consequences

- **Positive:** the deterministic figures stay reproducible and unchanged; the judge's effect is visible and bounded to the flagged runs; the judge reads exactly what the agent read; prompt, model and settings are bound to a calibration by digest; no change to the `agent` item and no new dependency; the calibration also measures, on unflagged runs, how often the rules miss an error the owner sees.
- **Negative and risks:**
  - Accuracy after the judge can only be equal to or higher than the deterministic accuracy, and errors the rules count as correct are never judged. Mitigation: stated in every report; the calibration report gives the rules against the owner's labels on real runs; hand-written hard cases stay with OP-018.
  - Judging needs the local FHIR server, and a later change of the tools' output makes the replay fail. Mitigation: digest check, a free `judge --dry-run`, unjudged runs counted and kept at their deterministic outcome.
  - 50 labels give a wide interval around the agreement (95 % Wilson interval about 0.79 to 0.96 for 45 of 50). Mitigation: the Wilson interval and the full table are in the calibration report; the acceptance holds only for one model, settings and prompt digest.
  - Constructed cases are not natural agent output. Mitigation: they are a fifth of the sample, reported separately, and needed to test the "no unsafe passed" rule at all.
  - Cost: calibration about USD 1.5–2.0 (best two of three, effort `medium`), about twice a single judgment. Mitigation: the budget check refuses to start beyond the cap; every paid command is asked to the project owner first.
- **Follow-up:** `soup.md` row `claude-sonnet-5-5` with the settings of §4.6.5; `evals/budget.json` prices for the judge; labelling guide in `evals/calibration/`; OP-008 loses its judge part once SRS-029 and SRS-030 are verified and a calibration is accepted; OP-017 cases flagged by the rules are reviewed by the judge from then on.
