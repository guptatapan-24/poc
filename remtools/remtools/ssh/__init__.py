"""SSH toolkit — ``ssh_run`` (run a command on a remote host), paramiko-backed.

The most sensitive toolkit: **off unless explicitly allowed**. Needs the ``ssh``
extra (``uv add 'remtools[ssh]'``); the factory raises a clear error if paramiko
is absent.
"""

from __future__ import annotations

from typing import List

from remadk.tools.base import RemTool, ToolContext, ToolResult, tool

__all__ = ["ssh_tools"]


def _require_paramiko() -> None:
    try:
        import paramiko  # noqa: F401
    except ImportError as exc:
        raise ImportError(
            "The 'ssh' toolkit needs paramiko. Install with: uv add 'remtools[ssh]'"
        ) from exc


def ssh_tools(*, timeout: int = 30) -> List[RemTool]:
    _require_paramiko()

    @tool(
        name="ssh_run",
        description="Run a command on a remote host over SSH and return its output.",
    )
    def ssh_run(
        ctx: ToolContext,
        host: str,
        command: str,
        username: str = "",
        password: str = "",
        key_filename: str = "",
        port: int = 22,
    ) -> ToolResult:
        import paramiko

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=host,
                port=port,
                username=username or None,
                password=password or None,
                key_filename=key_filename or None,
                timeout=timeout,
            )
            _, stdout, stderr = client.exec_command(command, timeout=timeout)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            code = stdout.channel.recv_exit_status()
        finally:
            client.close()
        body = f"exit={code}\nstdout:\n{out.rstrip()}"
        if err.strip():
            body += f"\nstderr:\n{err.rstrip()}"
        return ToolResult(ok=code == 0, content=body, meta={"exit_code": code})

    return [ssh_run]
