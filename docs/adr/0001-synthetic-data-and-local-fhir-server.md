# ADR 0001: Synthetic data from Synthea, served by a local HAPI FHIR server

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** HAZ-001, RC-001, RC-002, SRS-001 to SRS-004, OP-005

## Context

The agent and its evaluation need realistic FHIR R4 patient records. Real data are excluded by the intended use. The evaluation must be reproducible: the same commit must give the same expected answers.

## Options considered

1. **Public FHIR sandbox** (e.g. a public HAPI test server). No setup. But other users create, change and delete data at any time, so expected answers drift and results cannot be reproduced; and nothing guarantees the data are synthetic.
2. **Synthea bundles read from disk, no server.** Simple and reproducible. But the agent would not exercise a FHIR REST API, which is the realistic integration surface.
3. **Synthea cohort generated once with a pinned version and seed, committed with a manifest, loaded into a local HAPI FHIR server in Docker.** Reproducible, realistic REST surface, runs in CI as a service container. Costs a Docker dependency and a load step.

## Decision

Option 3. The cohort (about 50 patients, OP-005) is generated once, committed under `data/bundles/` with a manifest of digests (SRS-001), and loaded by a loader that accepts only manifest-listed synthetic bundles (SRS-002). The FHIR client talks only to allowlisted local hosts (SRS-003).

## Consequences

- **Positive:** every result is tied to a fixed dataset; CI can run integration tests and replayed evaluations without external services.
- **Negative and risks:** Synthea records are cleaner and more regular than real records, so results overstate performance on real data — stated in the system card and in every report. The committed bundles add a few MB to the repository.
- **Follow-up:** pin Synthea and the HAPI image digest in `soup.md`.
