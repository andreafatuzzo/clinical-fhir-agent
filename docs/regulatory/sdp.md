# Software development plan

_Inspired by IEC 62304 §5.1. Version 0.1, 2026-12-02. Status: draft, awaiting confirmation by the project owner._

## Revision history

| Version | Date | Changes |
|---|---|---|
| 0.1 | 2026-12-02 | First draft |

## 1. Purpose and scope

This plan states how clinical-fhir-agent is specified, designed, implemented, verified and released. It covers three software items ([`architecture.md`](architecture.md) §2):
- `data`: generation of the synthetic cohort, its manifest, and loading into the local FHIR server;
- `agent`: package `fhir_agent` — FHIR client, MCP server, agent loop, LLM provider interface;
- `eval`: package `fhir_agent_eval` — oracle, golden datasets, runner, scorers, statistics and reports.

## 2. Software safety classification

Class B is assumed for the process, on the reasoning in [`intended-use.md`](intended-use.md) §4 (OP-006). It is not a regulatory claim.

## 3. Lifecycle model

Incremental, one milestone at a time ([`milestones.md`](milestones.md)). For each milestone:
1. requirements drafted and **confirmed by the project owner** (`srs.md`), with the risk analysis updated;
2. detailed design in `architecture.md` and ADRs, **approved by the project owner**;
3. implementation with unit tests;
4. independent verification: requirement and system tests, and evaluation runs where the verification is an `evaluation`;
5. process review before merging into `main`.

Anything deferred or undecided is recorded as an open point ([`open-points.md`](open-points.md)).

### 3.1 Roles

| Role | Responsibility |
|---|---|
| Project owner | Intended use, requirements, risk acceptability, thresholds, architecture decisions, SOUP, every merge into `main` |
| Tech lead | Architecture, detailed design, ADR proposals, SOUP proposals |
| Developer | Implements `agent` and `data` with unit tests; verifies the requirements of `eval` |
| Evaluation engineer | Implements `eval`, builds the golden datasets; verifies the requirements of `agent` |
| Process reviewer | Read-only review of traceability, risk, evaluation honesty and repository hygiene before a release |

## 4. Configuration management

- Git with branches `feature/*` → `develop` → `main`; `main` changes only through reviewed pull requests with green CI. No force pushes.
- Version `0.N.0.dev0` while a milestone is in progress, in `pyproject.toml` and `src/fhir_agent/__init__.py`.
- All dependencies are pinned in `uv.lock`; the cohort is pinned by its manifest (SRS-001); LLM models by exact model ID (`soup.md`).
- Evaluation reports state the commit, model ID and settings, dataset and prompt digests, and cohort manifest digest.

## 5. Development standards and tools

### 5.1 In use

Python 3.12, uv, ruff (lint and format), mypy `--strict`, pytest, GitHub Actions.

### 5.2 Planned

HAPI FHIR in Docker (M0), the official MCP Python SDK (M1), an LLM provider SDK (M2) — each through `soup.md`.

### 5.3 AI-assisted development

The project is developed with the help of an AI coding assistant. What it is used for, which decisions stay with the project owner, and how its work is checked are described in [`../process/ai-assisted-development.md`](../process/ai-assisted-development.md). AI assistance changes who drafts the work, not the gates the work must pass.

## 6. Verification strategy

- **Unit tests** by the implementer, in `tests/unit/`.
- **Requirement tests** (`tests/requirements/`) and **system tests** (`tests/system/`) by the role that did **not** implement the item (§3.1), derived from the requirement statement and its pass criterion.
- **Evaluation** for the behaviour of the LLM agent: metrics, dataset split, number of runs and thresholds stated in the requirement; results in generated reports in `docs/validation/`.
- **Evaluation independence:** the golden datasets are built by the evaluation engineer from the FHIR data, never by an LLM and never by whoever writes the prompts. The datasets are split **by patient** into `dev` (used to improve the agent) and `test` (held out). Prompts are tuned on `dev` only; the `test` split is run at the end of a milestone, and every run is recorded in the report history.
- CI runs lint, format, type checks, unit and requirement tests, the traceability check, and (from M0) integration tests against a local FHIR server.

## 7. SOUP management

Every runtime dependency, external service and model is listed in [`soup.md`](soup.md) with its purpose and a review of its known anomalies before release.

## 8. Problem resolution

Defects found by verification are fixed by the implementer and re-verified by the verifier. Known anomalies at a release are listed in the release notes, each tied to an open point and to the risk analysis.

## 9. Deliverables

`srs.md`, `risk-analysis.md`, `architecture.md`, ADRs, `soup.md`, `open-points.md`, `traceability.md` (generated), evaluation reports (generated), and at M5 a system card.

## 10. Definition of done (per change)

CI green; requirements cited in code have verifying tests; traceability matrix regenerated; risk analysis reviewed; open points recorded; reviewed pull request.
