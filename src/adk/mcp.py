"""Attach MCP servers one by one, so one failure is reported and does not hide the others."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient

from .errors import ConfigError
from .redaction import redact_text
from .spec import McpServer

ATTACH_TIMEOUT_SECONDS = 30


@dataclass
class Attached:
    server: McpServer
    ok: bool
    tools: list[Any]
    error: str | None = None

    def report(self) -> dict[str, Any]:
        return {"server": self.server.name, "ok": self.ok, "tools": [t.name for t in self.tools], "error": self.error}


def _expand(values: dict[str, str]) -> dict[str, str]:
    out = {}
    for key, value in values.items():
        if value.startswith("env:"):
            name = value[4:]
            if name not in os.environ:
                raise ConfigError(f"env var {name} is not set")
            value = os.environ[name]
        out[key] = value
    return out


def normalize_server(entry: McpServer | str) -> McpServer:
    if isinstance(entry, McpServer):
        return entry
    env = "ADK_MCP_" + re.sub(r"[^A-Z0-9]", "_", entry.upper()) + "_URL"
    if env not in os.environ:
        raise ConfigError(f"env var {env} is not set")
    return McpServer(name=entry, url=os.environ[env])


async def _connection(server: McpServer, authenticator: Any) -> dict[str, Any]:
    if server.command:
        return {"transport": server.transport or "stdio", "command": server.command, "args": server.args,
                "env": {**os.environ, **_expand(server.env)}}
    if not server.url:
        raise ConfigError("it has neither url nor command")
    connection: dict[str, Any] = {"transport": server.transport or "streamable_http", "url": server.url}
    headers = _expand(server.headers)
    if server.use_agent_token:
        headers["Authorization"] = f"Bearer {await authenticator.client_token()}"
    if headers:
        connection["headers"] = headers
    return connection


async def attach_one(entry: McpServer | str, authenticator: Any) -> Attached:
    name = entry.name if isinstance(entry, McpServer) else entry
    try:
        server = normalize_server(entry)
    except ConfigError as e:
        return Attached(McpServer(name=name), False, [], redact_text(str(e)))
    try:
        connection = await _connection(server, authenticator)
        client = MultiServerMCPClient({server.name: connection}, tool_name_prefix=True)
        tools = await asyncio.wait_for(client.get_tools(server_name=server.name), ATTACH_TIMEOUT_SECONDS)
    except Exception as e:  # noqa: BLE001 - whatever went wrong, it is reported and the run decides
        cause = e
        while isinstance(cause, BaseExceptionGroup) and cause.exceptions:  # anyio wraps the real error
            cause = cause.exceptions[0]
        return Attached(server, False, [], redact_text(f"{type(cause).__name__}: {cause}")[:300])
    return Attached(server, True, tools)
