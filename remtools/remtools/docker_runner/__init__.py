"""DockerRunner toolkit — ``run_in_container``, hardened isolated execution.

If Docker is present, code runs in a hardened, throwaway container (no network,
read-only root, all caps dropped, PID/CPU/memory limits, tmpfs ``/tmp``) with the
sandbox dir bind-mounted at ``/work``. If Docker is absent it transparently falls
back to the folder-bound :class:`SandboxCodeExec`, so the tool always works.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List

from remadk.tools.base import RemTool, ToolContext, ToolResult, tool

from .._sandbox import ExecResult, SandboxCodeExec, docker_available

__all__ = ["docker_runner_tools", "DockerRunner"]


class DockerRunner:
    def __init__(
        self,
        sandbox: str,
        *,
        image: str = "python:3.12-slim",
        timeout: int = 60,
        memory: str = "256m",
        cpus: str = "1.0",
        pids: int = 128,
    ) -> None:
        self.sandbox = Path(sandbox).resolve()
        self.sandbox.mkdir(parents=True, exist_ok=True)
        self.image = image
        self.timeout = timeout
        self._fallback = SandboxCodeExec(sandbox, timeout=timeout)
        self._limits = {"memory": memory, "cpus": cpus, "pids": pids}

    def available(self) -> bool:
        return docker_available()

    def _docker_cmd(self, code: str) -> list[str]:
        lim = self._limits
        return [
            "docker", "run", "--rm",
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", str(lim["pids"]),
            "--memory", str(lim["memory"]),
            "--cpus", str(lim["cpus"]),
            "--tmpfs", "/tmp:rw,size=64m",
            "-v", f"{self.sandbox}:/work",
            "-w", "/work",
            self.image,
            "python", "-I", "-c", code,
        ]

    def run(self, code: str, language: str = "python") -> ExecResult:
        if language not in ("python", "py"):
            return ExecResult(False, 2, "", f"unsupported language: {language!r}", engine="docker")
        if not self.available():
            r = self._fallback.run_code(code, language)
            r.engine = "codeexec-fallback"
            return r
        try:
            proc = subprocess.run(
                self._docker_cmd(code), capture_output=True, text=True, timeout=self.timeout
            )
        except subprocess.TimeoutExpired:
            return ExecResult(False, 124, "", f"timed out after {self.timeout}s", engine="docker")
        except OSError as exc:  # pragma: no cover - docker disappeared mid-call
            r = self._fallback.run_code(code, language)
            r.engine = "codeexec-fallback"
            r.stderr = f"docker unavailable ({exc}); {r.stderr}"
            return r
        return ExecResult(proc.returncode == 0, proc.returncode, proc.stdout, proc.stderr, "docker")


def docker_runner_tools(sandbox: str, *, image: str = "python:3.12-slim") -> List[RemTool]:
    runner = DockerRunner(sandbox, image=image)

    @tool(
        name="run_in_container",
        description="Run Python code in a hardened, isolated Docker container bound to "
        "the sandbox dir (no network, read-only root, dropped caps, resource "
        "limits). Falls back to folder-bound local exec if Docker is absent.",
    )
    def run_in_container(ctx: ToolContext, code: str, language: str = "python") -> ToolResult:
        r = runner.run(code, language)
        return ToolResult(ok=r.ok, content=r.as_text(), meta={"engine": r.engine, "exit_code": r.exit_code})

    return [run_in_container]
