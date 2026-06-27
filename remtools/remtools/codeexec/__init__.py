"""SandboxCodeExec toolkit — ``run_code`` / ``run_shell``, folder-bound.

Opt-in. Code and shell run strictly with the agent's sandbox dir as the working
directory; every result is structured (no-fail contract). For OS-level isolation
of untrusted code, prefer the ``docker_runner`` toolkit.
"""

from __future__ import annotations

from typing import List

from remadk.tools.base import RemTool, ToolContext, ToolResult, tool

from .._sandbox import SandboxCodeExec

__all__ = ["codeexec_tools", "SandboxCodeExec"]


def codeexec_tools(sandbox: str, *, timeout: int = 30) -> List[RemTool]:
    ex = SandboxCodeExec(sandbox, timeout=timeout)

    @tool(
        name="run_code",
        description="Run Python code inside the agent's sandbox dir (folder-bound). "
        "Returns exit code + stdout/stderr.",
    )
    def run_code(ctx: ToolContext, code: str, language: str = "python") -> ToolResult:
        r = ex.run_code(code, language)
        return ToolResult(ok=r.ok, content=r.as_text(), meta={"exit_code": r.exit_code})

    @tool(
        name="run_shell",
        description="Run a shell command with the agent's sandbox dir as the working "
        "directory (folder-bound). Returns exit code + stdout/stderr.",
    )
    def run_shell(ctx: ToolContext, command: str) -> ToolResult:
        r = ex.run_shell(command)
        return ToolResult(ok=r.ok, content=r.as_text(), meta={"exit_code": r.exit_code})

    return [run_code, run_shell]
