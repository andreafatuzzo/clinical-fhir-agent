# ADR 0002: Own agent loop behind an LLM provider interface, structured answers

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** project owner (decision); tech lead (proposal)
- **Related:** HAZ-002, HAZ-003, HAZ-004, OP-002

## Context

The agent answers questions by calling read-only FHIR tools over MCP. Its answers must be measurable: which resources it cited, and whether it refused.

## Options considered

1. **Agent framework** (e.g. LangChain, LlamaIndex). Fast to start; hides the loop, prompts and retries behind abstractions that change often, and makes the behaviour harder to test and to document.
2. **Own tool-use loop (about 150 lines)** over the provider SDK, with an MCP client. Transparent and testable with a fake provider; retries, iteration cap and logging are ours to write.
3. **Free-text final answer**, parsed afterwards. Natural, but citations and refusals must be extracted heuristically.
4. **Structured final answer** through a `submit_answer` tool with a strict schema: `answer`, `citations` (FHIR `Type/id` references), `refused`, `refusal_reason`.

## Decision

Options 2 and 4. The loop depends on an `LLMProvider` interface; the Claude API is the default provider, and other providers (e.g. a local model) can be added behind the same interface. The model ID is pinned (`soup.md`, OP-002). The loop has a maximum number of tool calls and fails closed (refusal) when it is reached.

## Consequences

- **Positive:** citation validity and refusal behaviour are scored deterministically; tests run without network or API key.
- **Negative and risks:** the strict schema may lower answer fluency; the loop must be kept small and reviewed.
- **Follow-up:** provider settings in `soup.md`; tool and answer schemas in `architecture.md` at M1–M2.
