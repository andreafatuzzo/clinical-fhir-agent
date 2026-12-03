"""MCP tool session of the agent (SRS-014; architecture.md section 4.3.2).

One ``mcp.Client`` per session; many runs may share it. Only this module and
``mcp_server`` import ``mcp``.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Final, Protocol

from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer
from mcp_types import TextContent

from fhir_agent.llm.types import JsonObject, ToolSpec

TOOL_CALL_TIMEOUT_S: Final = 120.0


class ToolTransportError(Exception):
    """MCP channel failure (timeout, closed pipe, protocol error), not a tool error."""


class ToolSession(Protocol):
    transport: str

    async def list_tools(self) -> tuple[ToolSpec, ...]: ...

    async def call_tool(self, name: str, arguments: JsonObject) -> tuple[str, bool]:
        """Returns ``(text, is_error)``; raises ``ToolTransportError``."""
        ...


class _McpToolSession:
    def __init__(self, client: Client, transport: str) -> None:
        self._client = client
        self.transport = transport

    async def list_tools(self) -> tuple[ToolSpec, ...]:
        try:
            result = await self._client.list_tools()
        except Exception as exc:
            raise ToolTransportError(type(exc).__name__) from None
        return tuple(
            ToolSpec(t.name, t.description or "", dict(t.input_schema), strict=False)
            for t in result.tools
        )

    async def call_tool(self, name: str, arguments: JsonObject) -> tuple[str, bool]:
        try:
            result = await self._client.call_tool(
                name, arguments, read_timeout_seconds=TOOL_CALL_TIMEOUT_S
            )
        except Exception as exc:
            raise ToolTransportError(type(exc).__name__) from None
        blocks = result.content
        if len(blocks) != 1 or not isinstance(blocks[0], TextContent):
            raise ToolTransportError("unexpected tool result shape")
        return blocks[0].text, bool(result.is_error)


@asynccontextmanager
async def stdio_tool_session(fhir_base_url: str) -> AsyncIterator[ToolSession]:
    """Start ``python -m fhir_agent.mcp_server``; the caller validated the URL (SRS-003)."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fhir_agent.mcp_server"],
        env={"FHIR_BASE_URL": fhir_base_url},
    )
    async with AsyncExitStack() as stack:
        try:
            client = await stack.enter_async_context(Client(params))
        except Exception as exc:  # server failed to start (e.g. invalid interaction table)
            raise ToolTransportError(type(exc).__name__) from None
        yield _McpToolSession(client, "stdio")


@asynccontextmanager
async def in_process_tool_session(server: MCPServer) -> AsyncIterator[ToolSession]:
    async with Client(server) as client:
        yield _McpToolSession(client, "in_process")
