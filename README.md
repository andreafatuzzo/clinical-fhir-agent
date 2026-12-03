# clinical-fhir-agent

**An MCP server and LLM agent that answer clinical questions about synthetic FHIR R4 patients — with every answer cited, refusals when the data don't support an answer, and a reproducible evaluation of how often it gets things right.**

> ⚠️ **Not a medical device.** This is an engineering and portfolio project. It uses **synthetic data only** (Synthea), is not certified, and must not be used with real patient data or to make health decisions. See [intended use](docs/regulatory/intended-use.md).

---

## Why this project

Demos of LLM agents on medical data are easy; knowing **how often they are wrong, and how** is the hard part. This project treats the evaluation as the main deliverable:

- a golden set whose expected answers are **computed from the FHIR data**, not written from memory or by an LLM;
- a **dev/test split by patient**, so prompt tuning never sees the held-out data;
- metrics for **accuracy, hallucination, citation validity and correct refusal**, per question category, with confidence intervals over repeated runs;
- versioned, regenerable reports tied to a commit, a model ID and a dataset digest.

Development follows a lightweight version of the processes used for medical-device software (IEC 62304, ISO 14971): requirements, risk analysis with risk controls verified by evaluation metrics, SOUP list (the LLM included), and traceability enforced in CI.

## System overview

```
 Synthea cohort (pinned) ──► local HAPI FHIR R4 ◄── REST ── MCP server (read-only tools)
                                                                  ▲ MCP
                                                    LLM agent ────┘
                                                    → {answer, citations[], refused}
                                                                  ▲
                                   evaluation: oracle golden set → runner → scorers → report
```

Details: [architecture](docs/regulatory/architecture.md) and [ADRs](docs/adr/README.md).

## Status

**Milestone 0 (foundations) complete:** a pinned synthetic cohort of 50 patients, loaded into a local FHIR server by a loader that accepts only verified synthetic data. **Milestone 1 (MCP server) complete:** seven read-only tools over MCP, scoped to one patient, returning every value as recorded with the reference of its FHIR resource, and never a silently cut or silently empty list. **Milestone 2 (agent) complete:** an agent with one pinned model (`claude-haiku-5-5`) that ends every run with a structured answer citing the FHIR resources it used, or a refusal that names its cause; every citation, and every reference written in the answer text, must have been returned by a tool in the same run; one patient per conversation; drug interactions only from a curated table of FDA label text; every run recorded. Its accuracy and refusal behaviour are not measured yet: that is Milestone 3. **Milestone 3 (evaluation v1) in progress.** See [milestones](docs/regulatory/milestones.md).

| Milestone | Content |
|---|---|
| M0 | Repository, CI, process documents, synthetic cohort, local FHIR server |
| M1 | MCP server with read-only FHIR tools |
| M2 | Agent with cited answers and refusals |
| M3 | Evaluation v1: golden set, deterministic scorers, baseline report |
| M4 | Evaluation v2: hallucinations, calibrated judge, adversarial cases, held-out run |
| M5 | System card, final risk review, results |

### Drug–drug interaction table

`check_interaction` answers only from a small curated table: version 1.0.0, 15 entries. Each entry quotes U.S. FDA drug label text verbatim, retrieved from [openFDA](https://open.fda.gov) on 2026-12-03 (public domain, CC0 1.0), and cites the label's set ID, version and section. The table is limited to drug pairs that patients of the synthetic cohort take together. A script selected the candidate sentences (`scripts/build_interaction_table.py`); the project maintainer, who is not a pharmacist, checked them only for whether the quoted sentence concerns the pair, and the entries were not clinically reviewed. It is not a complete interaction database. "Severity" is the label section where the statement appears, not a clinical grade. A pair without an entry may still interact: the agent then says that the table has no entry, never that the drugs are safe together. openFDA's own notice applies: do not rely on openFDA to make decisions regarding medical care. Not for clinical use.

## Development

Requires [uv](https://docs.astral.sh/uv/) and Docker.

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run python scripts/traceability.py --check
```

Local FHIR server with the synthetic cohort, and the MCP server over stdio:

```sh
docker compose up -d
uv run python -m fhir_agent.fhir.loader load --wait 600   # first start of the server can take minutes
uv run python -m fhir_agent.mcp_server                    # FHIR_BASE_URL defaults to http://localhost:8080/fhir
```

Ask the agent one question (needs an Anthropic API key in `ANTHROPIC_API_KEY`, set for this command only; each run is appended to `runs/agent-runs.jsonl`):

```sh
uv run python -m fhir_agent ask "Which medications is patient <id> currently taking?"
```

## Documentation

| Document | Content |
|---|---|
| [Intended use](docs/regulatory/intended-use.md) | Purpose, scope, foreseeable misuse, assumed safety class |
| [Development plan](docs/regulatory/sdp.md) | Lifecycle, roles, verification strategy |
| [Requirements](docs/regulatory/srs.md) · [Traceability](docs/regulatory/traceability.md) | What the software must do, and how each requirement is verified |
| [Risk analysis](docs/regulatory/risk-analysis.md) | Hazards of a wrong answer and their controls |
| [SOUP](docs/regulatory/soup.md) | Third-party software, services and models |
| [Open points](docs/regulatory/open-points.md) | Pending decisions and known gaps |

## License

Code: [Apache-2.0](LICENSE).
