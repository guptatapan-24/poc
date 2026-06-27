"""MCP client — connect external MCP servers and expose their tools as RemTools.

A thin adapter over ``langchain-mcp-adapters``: discover an MCP server's tools,
wrap each LangChain tool as a :class:`~remadk.tools.base.RemTool` (same OpenAI
schema the loop already binds), so MCP tools drop straight into any agent's
registry with no special casing.

The heavy import (``langchain_mcp_adapters``) is lazy so core ``import remadk``
never requires the optional ``mcp`` extra.
"""

from __future__ import annotations

from typing import Any, Dict

from ..a2a.transport import run_sync  # reuse the established sync<-async bridge
from ..tools.base import RemTool, ToolContext, ToolResult


def _to_remtool(lc_tool: Any) -> RemTool:
    """Adapt one LangChain ``BaseTool`` (from MCP) into a RemTool."""
    from langchain_core.utils.function_calling import convert_to_openai_tool

    fn = convert_to_openai_tool(lc_tool)["function"]
    params = fn.get("parameters") or {"type": "object", "properties": {}}

    def _call(ctx: ToolContext, **kwargs: Any) -> ToolResult:
        # MCP tools are async-only (StructuredTool with no sync impl), so drive
        # ainvoke through the sync<-async bridge. run_sync hops to a worker thread
        # when a loop is already live (graph astream), else runs it directly.
        out = run_sync(lc_tool.ainvoke(kwargs))
        return ToolResult.success(out if isinstance(out, str) else str(out))

    return RemTool(
        _call,
        name=lc_tool.name,
        description=fn.get("description", "") or "",
        parameters=params,
        takes_ctx=True,
    )


def connect_mcp(servers: Dict[str, Dict[str, Any]]) -> list[RemTool]:
    """Connect one or more MCP servers and return their tools as RemTools.

    ``servers`` is the ``langchain-mcp-adapters`` connection map, e.g.::

        connect_mcp({"math": {"command": "python", "args": ["math_server.py"],
                              "transport": "stdio"}})
        connect_mcp({"docs": {"url": "http://host/mcp",
                              "transport": "streamable_http"}})

    Add the result to an agent with ``agent.add_tools(connect_mcp(...))``.
    """
    try:
        from langchain_mcp_adapters.client import MultiServerMCPClient
    except ImportError as exc:  # optional extra
        raise ImportError(
            "MCP support needs the 'mcp' extra: uv add 'remadk[mcp]' "
            "(installs langchain-mcp-adapters)."
        ) from exc

    client = MultiServerMCPClient(servers)
    lc_tools = run_sync(client.get_tools())
    return [_to_remtool(t) for t in lc_tools]


__all__ = ["connect_mcp"]
