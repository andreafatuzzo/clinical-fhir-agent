# Evaluation datasets

Golden datasets built by the oracle in `fhir_agent_eval` from the committed synthetic cohort, plus hand-written hard cases checked against it ([ADR 0003](../docs/adr/0003-evaluation-design.md)).

- `datasets/dev.jsonl`: used to develop and tune the agent.
- `datasets/test.jsonl`: held out; run only at the end of a milestone, and every run is recorded.

The split is by patient: no patient appears in both. Arrives with Milestone 3.
