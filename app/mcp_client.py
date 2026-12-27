"""Reusable MCP Streamable HTTP client adapter used by Genie.

Connects to the exact same authenticated /mcp endpoint using the official Python
MCP SDK (`mcp.client.streamable_http.streamable_http_client` + `ClientSession`).
- When `settings.mcp_server_url` is set, connects over HTTP to that remote URL.
- Otherwise, connects directly to the in-process FastAPI ASGI app via
  `httpx.ASGITransport` so single-process deployments never deadlock on self-calls.
"""
import json
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.config import settings


def _parse_tool_result(result: Any) -> dict[str, Any]:
    """Extract structured JSON dictionary from an MCP CallToolResult."""
    if getattr(result, "structuredContent", None):
        sc = result.structuredContent
        if isinstance(sc, dict):
            return sc
    content = getattr(result, "content", None) or []
    texts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            texts.append(text)
    if texts:
        joined = "\n".join(texts).strip()
        try:
            parsed = json.loads(joined)
            if isinstance(parsed, dict):
                return parsed
            return {"data": parsed}
        except json.JSONDecodeError:
            if getattr(result, "isError", False):
                return {"error": joined, "status_code": 400}
            return {"text": joined}
    if getattr(result, "isError", False):
        return {"error": "MCP tool call failed", "status_code": 500}
    return {}


class MCPToolClient:
    """Executes authenticated MCP tool calls with the caller's Bearer JWT token."""

    def __init__(self, bearer_token: str, asgi_app: Any = None, server_url: str | None = None):
        self.bearer_token = bearer_token
        self.asgi_app = asgi_app
        self.server_url = (server_url if server_url is not None else settings.mcp_server_url).strip()

    def _endpoint_and_client(self) -> tuple[str, httpx.AsyncClient]:
        headers = {"Authorization": f"Bearer {self.bearer_token}"}
        timeout = httpx.Timeout(30.0, read=60.0)
        if self.server_url:
            return self.server_url, httpx.AsyncClient(headers=headers, timeout=timeout)
        if self.asgi_app is None:
            raise RuntimeError("Either MCP_SERVER_URL or an in-process ASGI app is required")
        transport = httpx.ASGITransport(app=self.asgi_app)
        return (
            "http://twiggy.internal/mcp",
            httpx.AsyncClient(transport=transport, headers=headers, timeout=timeout),
        )

    async def list_tools(self) -> list[dict[str, Any]]:
        url, http_client = self._endpoint_and_client()
        async with http_client, streamable_http_client(url, http_client=http_client) as (
            read_stream,
            write_stream,
            _,
        ), ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            listed = await session.list_tools()
            return [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "inputSchema": t.inputSchema,
                }
                for t in listed.tools
            ]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        url, http_client = self._endpoint_and_client()
        async with http_client, streamable_http_client(url, http_client=http_client) as (
            read_stream,
            write_stream,
            _,
        ), ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(name, arguments or {})
            return _parse_tool_result(result)
