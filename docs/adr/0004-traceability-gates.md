# ADR 0004: Requirement tagging and traceability gates in CI

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** `sdp.md` §6, `srs.md` Conventions

## Context

Requirements, code, tests, risk controls and open points must stay consistent without manual bookkeeping, and independence of verification must be visible.

## Options considered

1. A hand-maintained traceability matrix: drifts quickly.
2. A requirements-management tool: heavy for the project size.
3. IDs in plain text, collected by a script that generates the matrix and fails CI on inconsistencies.

## Decision

Option 3, with `scripts/traceability.py`:
- Requirements are `### SRS-NNN: Title` headings with `Software item`, `Milestone`, `Verification level` and `Risk controls` fields.
- Implementing code cites the ID in a comment or docstring (`src/`, `scripts/`); verifying tests carry `@pytest.mark.requirement("SRS-NNN")`, only in `tests/requirements/` (level `Requirement`) or `tests/system/` (level `System`).
- `--check` fails CI when an ID anywhere is undefined, an implemented requirement has no verifying test, a marker is in the wrong folder, a requirement names an unknown item, milestone or level, an open point cites an unknown ID, or the generated matrix is stale.

## Consequences

- **Positive:** the matrix is always current; "implemented but unverified" cannot be merged.
- **Negative and risks:** example IDs in scanned files break CI (use `SRS-NNN` in prose); the script itself needs unit tests (`tests/unit/test_traceability.py`).
