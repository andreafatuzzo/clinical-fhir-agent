# SOUP list (Software Of Unknown Provenance)

_Inspired by IEC 62304 §8.1.2. Every new runtime dependency, external service or LLM model is added here in the same change that introduces it._

## Runtime dependencies

| Name | Item | Version constraint | Version reviewed | Purpose | Known anomalies reviewed |
|---|---|---|---|---|---|
| Python (CPython) | all | 3.12 (`.python-version`; `requires-python = ">=3.12"`) | — | Interpreter and standard library | Not yet reviewed |

The exact resolved versions are in `uv.lock`. Dev-only tools (pytest, ruff, mypy) are not SOUP.

## LLM models

A model is SOUP: its behaviour is not specified by its supplier in a verifiable way and can change between versions. Each row names the exact model ID (never a moving alias) and the settings that affect output. Changing a row invalidates comparisons with earlier evaluation reports.

| Model ID | Provider | Used by | Settings | Version reviewed | Known limitations reviewed |
|---|---|---|---|---|---|
| To be chosen (OP-002) | | | | | |

## Tools and services used to produce or serve the data

| Name | Version | Purpose | Notes |
|---|---|---|---|
| Synthea | To be pinned (OP-005) | Generates the synthetic cohort | Run once; output committed with its manifest (SRS-001) |
| HAPI FHIR JPA server | To be pinned with the container image digest | Local FHIR R4 server for development, tests and evaluation | Docker image; never exposed beyond localhost |
