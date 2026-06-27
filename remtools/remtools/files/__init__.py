"""Files toolkit — ``read_file`` / ``write_file`` / ``list_dir``, sandbox-confined.

Every path goes through :class:`SandboxFS`, so reads/writes outside the agent's
sandbox dir are refused (returned as an error observation, never a crash).
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from remadk.tools.base import RemTool, ToolContext, ToolResult, tool

from .._sandbox import SandboxFS

__all__ = ["files_tools"]

_MAX_READ = 200_000  # chars — keep observations bounded


def files_tools(sandbox: str) -> List[RemTool]:
    fs = SandboxFS(sandbox)

    @tool(name="read_file", description="Read a UTF-8 text file inside the sandbox dir.")
    def read_file(ctx: ToolContext, path: str) -> ToolResult:
        try:
            p = fs.resolve(path)
        except ValueError as exc:
            return ToolResult.error(str(exc))
        if not p.is_file():
            return ToolResult.error(f"not a file: {path}")
        text = p.read_text(encoding="utf-8", errors="replace")
        truncated = len(text) > _MAX_READ
        return ToolResult.success(text[:_MAX_READ], truncated=truncated)

    @tool(name="write_file", description="Write a UTF-8 text file inside the sandbox dir (creates parents).")
    def write_file(ctx: ToolContext, path: str, content: str) -> ToolResult:
        try:
            p = fs.resolve(path)
        except ValueError as exc:
            return ToolResult.error(str(exc))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return ToolResult.success(f"wrote {len(content)} chars to {path}")

    @tool(name="list_dir", description="List entries of a directory inside the sandbox dir.")
    def list_dir(ctx: ToolContext, path: str = ".") -> ToolResult:
        try:
            p = fs.resolve(path)
        except ValueError as exc:
            return ToolResult.error(str(exc))
        if not p.is_dir():
            return ToolResult.error(f"not a directory: {path}")
        entries = sorted(f"{c.name}{'/' if c.is_dir() else ''}" for c in p.iterdir())
        return ToolResult.success("\n".join(entries) or "(empty)")

    return [read_file, write_file, list_dir]
