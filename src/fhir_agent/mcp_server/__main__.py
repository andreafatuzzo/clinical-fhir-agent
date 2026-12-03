"""``python -m fhir_agent.mcp_server``: stdio MCP server (SRS-005; architecture.md 4.2.2).

Exit codes: 0 normal end, 2 usage, 3 invalid interaction table (SRS-016), 4 FHIR host
not allowed.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from dataclasses import replace
from typing import Final

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import HostNotAllowedError
from fhir_agent.interactions.table import InteractionTableError, load_table
from fhir_agent.mcp_server.server import build_server

TOOL_TIMEOUT_S: Final = 30.0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print("usage: python -m fhir_agent.mcp_server (no arguments)", file=sys.stderr)
        return 2
    # stdout carries the protocol: log to stderr only.
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    try:
        table = load_table()
    except InteractionTableError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    try:
        client = FhirClient(replace(FhirSettings.from_env(), timeout_s=TOOL_TIMEOUT_S))
    except HostNotAllowedError as exc:
        print(str(exc), file=sys.stderr)
        return 4
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    with client:
        build_server(client, table).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
