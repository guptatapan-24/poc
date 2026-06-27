"""Folder-bound sandbox primitives shared by the exec/files toolkits.

``SandboxFS`` is the single chokepoint that confines every path to the agent's
sandbox root — any ``..`` traversal or absolute path that resolves outside the
root is rejected *before* a file is ever touched. ``SandboxCodeExec`` runs code
and shell strictly with the sandbox as the working directory under a **no-fail
contract**: a non-zero exit, a timeout, or a missing interpreter all come back as
a structured result, never an exception.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict


class SandboxFS:
    """Resolve paths relative to a fixed root, refusing any escape."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def resolve(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"path escapes sandbox: {rel!r}")
        return p


@dataclass
class ExecResult:
    ok: bool
    exit_code: int
    stdout: str
    stderr: str
    engine: str = "codeexec"

    def as_text(self) -> str:
        parts = [f"[{self.engine}] exit={self.exit_code}"]
        if self.stdout:
            parts.append(f"stdout:\n{self.stdout.rstrip()}")
        if self.stderr:
            parts.append(f"stderr:\n{self.stderr.rstrip()}")
        return "\n".join(parts)


class SandboxCodeExec:
    """Run python/shell with the sandbox dir as cwd. Never raises to the caller."""

    def __init__(self, root: str | Path, *, timeout: int = 30) -> None:
        self.fs = SandboxFS(root)
        self.timeout = timeout

    @property
    def root(self) -> Path:
        return self.fs.root

    def _run(self, cmd: list[str] | str, *, shell: bool = False) -> ExecResult:
        try:
            proc = subprocess.run(
                cmd,
                shell=shell,
                cwd=str(self.root),
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            return ExecResult(False, 124, "", f"timed out after {self.timeout}s")
        except FileNotFoundError as exc:
            return ExecResult(False, 127, "", f"interpreter not found: {exc}")
        except OSError as exc:  # pragma: no cover - platform edge
            return ExecResult(False, 1, "", f"exec error: {exc}")
        return ExecResult(proc.returncode == 0, proc.returncode, proc.stdout, proc.stderr)

    def run_code(self, code: str, language: str = "python") -> ExecResult:
        if language not in ("python", "py"):
            return ExecResult(False, 2, "", f"unsupported language: {language!r} (use 'python')")
        return self._run([sys.executable, "-I", "-c", code])

    def run_shell(self, command: str) -> ExecResult:
        return self._run(command, shell=True)


def docker_available() -> bool:
    import shutil

    return shutil.which("docker") is not None
