"""CLI: ``python -m fhir_agent ask [--model M] [--record PATH] [--manifest PATH] QUESTION`` (SRS-017, SRS-018).

Architecture.md section 4.3.14. Exit codes: 0 a final answer was produced (answered or
refused: a refusal is a valid outcome), 2 usage, 3 configuration (key missing, unknown model,
host not allowed, manifest unreadable or invalid), 5 the MCP server failed to start, 1 unexpected. No output ever includes
an exception text from the LLM SDK (SRS-018).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

import anyio

from fhir_agent.agent.loop import Agent, RunResult
from fhir_agent.agent.prompts import reference_date_from_manifest
from fhir_agent.agent.record import append_record
from fhir_agent.agent.session import ToolTransportError, stdio_tool_session
from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import HostNotAllowedError, ManifestError
from fhir_agent.llm.anthropic_provider import AnthropicProvider, api_key_from_env
from fhir_agent.llm.settings import MODELS
from fhir_agent.llm.types import ConfigurationError

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_RECORD = Path("runs") / "agent-runs.jsonl"
DEFAULT_MANIFEST = Path("data") / "bundles" / "manifest.json"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(message, file=sys.stderr)
        raise SystemExit(2)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m fhir_agent")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    ask = sub.add_parser("ask", help="ask one question about one synthetic patient")
    ask.add_argument("--model", default=DEFAULT_MODEL, choices=sorted(MODELS))
    ask.add_argument("--record", type=Path, default=DEFAULT_RECORD)
    ask.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    ask.add_argument("question")
    return parser


async def _run(model: str, question: str, manifest: Path) -> RunResult:
    reference_date = reference_date_from_manifest(manifest)  # SRS-023: never the clock
    settings = FhirSettings.from_env()
    FhirClient(settings).close()  # validates the host allowlist before any subprocess (SRS-003)
    provider = AnthropicProvider(MODELS[model], api_key=api_key_from_env())
    async with stdio_tool_session(settings.base_url) as session:
        agent = Agent(
            provider, session, reference_date=reference_date, fhir_base_url=settings.base_url
        )
        return await agent.run(question)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    try:
        args = _parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    question: str = args.question
    if not question.strip() or len(question.strip()) > 4000:
        print("question must have 1 to 4000 characters", file=sys.stderr)
        return 2
    try:
        result = anyio.run(_run, args.model, question, args.manifest)
    except (ConfigurationError, HostNotAllowedError, ManifestError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 3
    except ToolTransportError:
        print("the MCP tool server failed to start or stopped", file=sys.stderr)
        return 5
    except Exception as exc:  # no exception text: it may come from the SDK (SRS-018)
        print(f"unexpected error: {type(exc).__name__}", file=sys.stderr)
        return 1
    append_record(args.record, result.record)
    final = result.answer
    print(json.dumps(final.to_json(), ensure_ascii=False, separators=(",", ":")))
    usage = result.record.usage_total
    print(
        f"{'refused' if final.refused else 'answered'}"
        f" cause={final.refusal_cause or '-'}"
        f" tool_calls={len(result.record.tool_calls)}"
        f" tokens_in={usage.input_tokens} tokens_out={usage.output_tokens}"
        f" record={args.record}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
