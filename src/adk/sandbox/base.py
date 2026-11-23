"""The `Sandbox` protocol: where an agent's commands run, and how its files are read and written there.

A sandbox is started lazily (`ensure`), runs one shell command at a time per call (`exec`, with a timeout, streamed
output and an exit code), reads, writes and lists files of its workspace, and is closed by the host (`close`). Two
flags change how it runs: `readonly` (the workspace cannot be written) and `network` (off by default).

Backends shipped with ADK: `DockerSandbox` (a locked-down local container) and `HttpSandbox` (a central sandbox
service over REST). A host may bring its own: anything with these members works.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Protocol, runtime_checkable

#: Output kept from one command: the head and the tail survive, the middle is cut.
OUTPUT_KEEP = 200_000


class SandboxError(RuntimeError):
    """The sandbox could not do what was asked (not started, refused by a limit, gone)."""


class SandboxRefused(SandboxError):
    """A limit or a policy refused a sandbox or an action in it (too many containers, a service's 429)."""


@dataclass
class ExecResult:
    """One command's end. `code` is the exit code (124 or -9 when it timed out, 125 when the sandbox vanished)."""

    code: int
    output: str
    seconds: float
    timed_out: bool = False
    truncated: bool = False


@runtime_checkable
class Sandbox(Protocol):
    """Every backend has these. `exec` and the file calls are synchronous (ADK runs them in a worker thread); they
    start the sandbox when it is not running."""

    readonly: bool
    network: bool

    @property
    def id(self) -> str: ...

    def ensure(self, *, readonly: bool | None = None, network: bool | None = None) -> None:
        """Start it, or keep the running one when the flags match; a change of flag may replace the container (the
        workspace is kept)."""

    def exec(self, command: str, *, timeout: int = 600, on_output: Callable[[str], None] | None = None) -> ExecResult:
        """Run `command` with a shell in the workspace. Output (stdout and stderr merged) is passed to `on_output` as it
        arrives. Past `timeout` seconds the command is killed inside the sandbox and `timed_out` is set."""

    def read_file(self, path: str) -> bytes: ...

    def write_file(self, path: str, data: bytes) -> None: ...

    def list_files(self, path: str = "") -> list[dict[str, Any]]:
        """Entries `{name, type, size}`; `type` is file, dir, link or other. Links are never followed."""

    def close(self) -> None:
        """Stop and remove it. Safe to call twice."""


def keep(text: str, limit: int = OUTPUT_KEEP) -> tuple[str, bool]:
    """(text, truncated): the head and tail of a long output."""
    if len(text) <= limit:
        return text, False
    head = limit // 3
    return text[:head] + f"\n[... {len(text) - limit} characters cut ...]\n" + text[-(limit - head):], True


def shape_output(text: str, *, head: int = 15, tail: int = 40, failure_lines: int = 30,
                 failure_pattern: str | None = None, max_chars: int = 3500, line_chars: int = 300) -> str:
    """A command's output for a model: the first `head` lines, up to `failure_lines` matching lines from the middle,
    the last `tail` lines (a note says how many were skipped), long lines cut, then at most `max_chars` (0: no cap)."""
    lines = text.splitlines()

    def cut(ln: str) -> str:
        return ln if not line_chars or len(ln) <= line_chars else ln[:line_chars] + "..."

    if len(lines) <= head + tail:
        if any(line_chars and len(ln) > line_chars for ln in lines):
            out = "\n".join(map(cut, lines))
        else:
            out = text
    else:
        middle = lines[head:len(lines) - tail]
        pattern = re.compile(failure_pattern, re.M) if failure_pattern and failure_lines else None
        picked = [ln for ln in middle if pattern.search(ln)][:failure_lines] if pattern else []
        skipped = len(middle) - len(picked)
        note = f"[... {skipped} lines skipped; failure lines kept ...]" if picked else f"[... {skipped} lines skipped ...]"
        out = "\n".join([*map(cut, lines[:head]), note, *map(cut, picked),
                         *map(cut, lines[len(lines) - tail:] if tail else [])])
    if max_chars and len(out) > max_chars:
        first = max_chars // 3
        out = out[:first] + f"\n[... {len(out) - max_chars} characters cut ...]\n" + out[len(out) - (max_chars - first):]
    return out


def supports_network(sandbox: Any) -> bool:
    """False when the backend decides network reach itself (it says so with `network_switch = False`)."""
    return bool(getattr(sandbox, "network_switch", True))
