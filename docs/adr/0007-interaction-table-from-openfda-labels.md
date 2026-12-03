# ADR 0007: Interaction table built offline from a committed openFDA label snapshot, verbatim sentences, severity as label placement, reviewed entries

- **Status:** Accepted (project owner, 2026-12-03)
- **Date:** 2026-12-03
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** SRS-016, HAZ-004, HAZ-009, RC-008, OP-010 (closed), OP-015, [`architecture.md`](../regulatory/architecture.md) §4.3.11, §4.3.15

## Context

`check_interaction` answers from a versioned, curated table (SRS-016); a pair not in the table is "no entry", never "no interaction" (RC-008, HAZ-009). On 2026-12-03 the project owner chose U.S. FDA drug labels from the openFDA drug label endpoint as the source (public domain, CC0 1.0), instead of the ONC high-priority list (OP-010 closed). OP-015 asks how to build the table: which pairs, which label, which statement, which severity, and who reviews.

Facts, checked against the openFDA API on 2026-12-03 (about 60 requests; `architecture.md` §4.3.11, "Preliminary check of the source"):
- The label records carry `set_id`, `id`, `version`, `effective_time` and the sections as lists of flat strings (`boxed_warning`, `contraindications`, `warnings_and_cautions`, `drug_interactions`; older labels `warnings` and `precautions`; OTC labels `do_not_use`, `ask_doctor`, `ask_doctor_or_pharmacist`, `stop_use` and no `drug_interactions`). `openfda` holds `rxcui` (clinical-drug level, the same codes as the cohort), `application_number`, `substance_name`, `route`, `brand_name`, `generic_name`. Only the current version of each label is served, and the data change weekly.
- Labels have no severity scale.
- One clinical drug has many labels, mostly repackagers (simvastatin 20 mg: 42 labels, one under the NDA); the newest is usually a repackager. Authorized generics carry the NDA number.
- 8 of the 36 active cohort products have no label by RxCUI (astemizole has none at all: it was withdrawn).
- Sections concatenate the Highlights and the full text (repeated sentences) and flatten tables. In 15 labels, 209 of 257 sentences that mention a cohort partner did so through a class phrase, mostly "opioid" inside opioid labels.
- The project owner is not a clinical pharmacist; the product is not a medical device. Budget: one step of M2 in a ~42-hour project.

## Options considered

1. **Scope.** (a) All in-scope pairs: two different active requests of one patient (recommended): the cost is per label (~35), not per pair. (b) Pairs above a frequency threshold: saves little, and leaves pairs that the M3 evaluation asks about without a source check.
2. **Retrieval.** (a) Live lookup at run time: not reproducible, network at run time. (b) Hand-copied entries: unverifiable, error-prone. (c) A committed script that selects one label per cohort product by a fixed rule (NDA, then BLA, then ANDA, then other; newest; smallest `set_id`) and snapshots the scanned sections in the repository (recommended): reproducible without the network, auditable, CC0 allows redistribution. "Newest label" alone was rejected because it selects repackager labels.
3. **Extraction.** (a) An LLM reads the label and writes entries: not deterministic, and a generated text is not a source. (b) Name mentions only: misses NSAID, insulin and opioid statements, which labels state by class. (c) Name mentions plus a small configured class map, where each membership is backed by a verbatim sentence of the member's own label, and classes of the label's own drug are excluded (recommended).
4. **Severity** (the owner's decision). Option A (recommended): `severity` names the label section where the statement appears (`label section: Boxed Warning`, `label section: Contraindications`, `label section: Warnings and Precautions`, `label section: Drug Interactions`, OTC equivalents); always true, checkable against the cited label, no local grading. It reads less like a severity, and the tool description must explain it. Option B: a three-level local scale (`contraindicated or boxed warning`, `warning`, `described in label`), easier to read. But it invents a grade the source does not give, and "described in label" can read as "minor", an under-reading close to HAZ-009. For example, the clopidogrel–opioid statement is only under Drug Interactions.
5. **Review.** (a) No human review, all candidates included and labelled "unreviewed": the mechanical match includes sentences that do not concern the pair. (b) A clinical pharmacist: not available to the project. (c) The project owner checks extraction fidelity only, with a fixed checklist, one decision per candidate group recorded in a committed file; the build fails on a missing or stale decision (recommended; about 30–60 groups).

## Decision

Accepted by the project owner on 2026-12-03: options 1a, 2c, 3c, 4A and 5c, stated in full in `architecture.md` §4.3.11:
- Scope: every pair of distinct ingredients from two different active `MedicationRequest`s of one cohort patient; no threshold.
- `scripts/build_interaction_table.py` (item `data`): `fetch` (network, run once per table version) selects one label per cohort product by the stated rule and writes `data/interactions/labels/`; `build` (offline, deterministic) produces `data/interactions/candidates.json` and `src/fhir_agent/interactions/table.json` from config, snapshot, bundles and `data/interactions/review.json`; `build --check` runs in CI. The agent never contacts openFDA.
- Extraction: sentences of the scanned sections that name the partner ingredient, a synonym, or a configured class phrase with a recorded label basis (classes of the label's own product excluded); both directions are separate entries; entry text is verbatim.
- Severity: option A (the label section), set as `SEVERITY_VALUES` in the table code and in the build.
- Review: by the project owner, extraction fidelity only, recorded per group; "when in doubt, reject".
- Table format: `sources` gain `set_id`, `spl_version`, `effective_time`; `ingredients` use `rxnorm_codes` (the cohort's clinical-drug RxCUIs) instead of one ingredient RxCUI; `severity` from the fixed set.
- Proposed new requirement (item `data`, M2, wording for the owner; ID assigned when confirmed): "The curated interaction table shall be produced by a committed script, offline and deterministically, from a committed snapshot of openFDA drug labels and a committed review record; every entry shall quote verbatim sentences of the cited label, identified by set ID, version, effective date and section, shall concern two ingredients taken in different active medication requests by one cohort patient, and shall be included only when the review record accepts it." Verification: test (§4.3.15).

## Consequences

- **Positive:** every entry can be checked by anyone against a public label at a recorded version. The table is reproducible without the network, and the review is traceable. No clinical knowledge is written from memory or generated. The no-entry path stays the default.
- **Negative and risks:**
  - Coverage is low (an expected 15–30 entries): most interaction questions get "no entry". That is the safe reading, and RC-008 already covers it.
  - A label sentence can be attributed to the wrong pair, or read as more or less serious than intended. Mitigations: verbatim text with its section, the review checklist, and the cited set ID and version.
  - The snapshot ages: the date is in each source, and a refresh is a new MINOR version with re-review of changed groups only.
  - The reviewer is not a clinician: the README and the intended use say so.
  - The extraction misses mechanism-only statements (e.g. "strong CYP3A4 inhibitors") unless a class with a basis covers them.
  - Suggested to the risk analysis: a cause "table entry not supported by, or misplaced from, the cited label" under HAZ-004 or a new hazard, controlled by the build checks and the review.
- **Follow-up:** owner decisions taken on 2026-12-03: severity option A, a build requirement of its own, review by the project owner, and a new cause of HAZ-004 for a misattributed entry. Update `soup.md` (openFDA as a data source; table row) and the README and intended use (text in the handoff). The developer implements the format change and the script; the evaluation engineer writes the build and SRS-016 tests. OP-015 stays open until the first reviewed table (version 1.0.0) is committed.
