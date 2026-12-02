# Development with AI assistance

_Status: living document. Last updated 2026-12-02._

This project is developed with the help of an AI coding assistant, as disclosed in the software development plan ([`sdp.md`](../regulatory/sdp.md) §5.3). In short: AI assistance changes who drafts the work, not the gates the work must pass.

Note the difference between two uses of AI in this repository:
- **in the product**, an LLM is a component of the agent (a SOUP item with a pinned model ID, [`soup.md`](../regulatory/soup.md)), and its behaviour is what the evaluation measures;
- **in development**, an AI assistant drafts code, tests and documents. It is a tool, not part of the product.

## What the assistant is used for

- Drafting production code and unit tests.
- Drafting requirement tests and evaluation datasets from the requirements and the data.
- Drafting documentation: requirement and risk proposals, architecture, ADRs.
- Process reviews before merging, and routine work (refactoring, lint, CI configuration).

## Decisions that stay with the project owner

- The intended use and the assumed safety class.
- Every version of the requirements and the risk analysis, including severity, probability and acceptability.
- Evaluation thresholds, the choice of models, and every new SOUP item.
- Architecture decisions (every ADR) and every merge into `main`.
- The labels used to calibrate the LLM judge.

A proposal from the assistant on any of these is only a proposal until the owner accepts it.

## The same gates for every change

- Pull requests only; `main` is protected and changes only by merging a reviewed pull request with green CI.
- CI: lint and format, strict type checks, tests, and the traceability check ([ADR 0004](../adr/0004-traceability-gates.md)).
- Independent verification: the role that implements an item never writes its requirement tests, and whoever writes the agent's prompts never sees the held-out evaluation split (`sdp.md` §6).
- Generated results only: evaluation reports are produced by scripts, never edited by hand.
