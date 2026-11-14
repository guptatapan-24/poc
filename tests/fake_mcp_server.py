"""A real MCP server over stdio, for test_telemetry_mcp.py. Local, offline."""

from mcp.server.fastmcp import FastMCP

server = FastMCP("files")


@server.tool()
def read(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


if __name__ == "__main__":
    server.run(transport="stdio")
