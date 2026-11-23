"""One agent's view of a sandbox it shares with others: the same sandbox, read-only or writable for this agent.

A team (`adk.swarm`) runs one sandbox for all its roles; the worker writes, the verifiers and researchers run their
commands on a read-only mount. Each role gets a `SandboxView` of the one sandbox. Before a command runs, the view makes
sure the sandbox has its mode (`ensure(readonly=...)`; for docker that recreates the container, the workspace being a
bind mount, nothing is lost). Views of one sandbox share a `ModeGate`: commands of the same mode run side by side, a
change of mode waits until the running commands of the other mode have finished, so no command ever sees its mount
change under it. `close()` does nothing: whoever made the sandbox closes it.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any, Callable, Iterator

from .base import ExecResult


class ModeGate:
    """Serialises mode changes of one shared sandbox; commands of one mode run concurrently."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._mode: bool | None = None
        self._active = 0

    @contextlib.contextmanager
    def hold(self, sandbox: Any, readonly: bool) -> Iterator[None]:
        with self._cond:
            while self._active and self._mode != readonly:
                self._cond.wait()
            if not self._active:
                sandbox.ensure(readonly=readonly)  # nobody runs while the mode changes (or is confirmed)
                self._mode = readonly
            self._active += 1
        try:
            yield
        finally:
            with self._cond:
                self._active -= 1
                if not self._active:
                    self._cond.notify_all()

    def exclusive(self, fn: Callable[[], Any]) -> Any:
        """Run `fn` while no command of any mode runs (a network switch, for example)."""
        with self._cond:
            while self._active:
                self._cond.wait()
            result = fn()
            self._mode = None  # whatever fn did, the next command confirms its mode
            return result


class SandboxView:
    """`SandboxView(sandbox, readonly=True)`: the `adk.sandbox.Sandbox` protocol over a shared sandbox, in one mode.

    A read-only view never writes (its `write_file` refuses), and ADK treats it as a read-only sandbox: the agent's file
    tools are read-only and `[surface] writable` does not refuse its `execute`. Pass the same `gate` to every view of
    one sandbox (`views(sandbox)` does)."""

    def __init__(self, sandbox: Any, readonly: bool, gate: ModeGate | None = None) -> None:
        self.sandbox = sandbox
        self.readonly = bool(readonly)
        self.gate = gate or ModeGate()
        self.network_switch = getattr(sandbox, "network_switch", True)

    def __repr__(self) -> str:
        return f"SandboxView({self.sandbox!r}, readonly={self.readonly})"

    @property
    def id(self) -> str:
        return str(self.sandbox.id)

    @property
    def workdir(self) -> str:
        return str(getattr(self.sandbox, "workdir", "") or "")

    @property
    def network(self) -> bool:
        return bool(getattr(self.sandbox, "network", False))

    def ensure(self, *, readonly: bool | None = None, network: bool | None = None) -> None:
        mode = self.readonly if readonly is None else readonly
        if self.readonly and not mode:
            raise PermissionError("this view of the sandbox is read-only")
        self.gate.exclusive(lambda: self.sandbox.ensure(readonly=mode, network=network))

    def exec(self, command: str, *, timeout: int = 600, on_output: Callable[[str], None] | None = None) -> ExecResult:
        with self.gate.hold(self.sandbox, self.readonly):
            return self.sandbox.exec(command, timeout=timeout, on_output=on_output)

    def read_file(self, path: str) -> bytes:
        return self.sandbox.read_file(path)

    def write_file(self, path: str, data: bytes) -> None:
        if self.readonly:
            raise PermissionError(f"the sandbox is read-only for this agent: {path} was not written")
        with self.gate.hold(self.sandbox, False):
            self.sandbox.write_file(path, data)

    def list_files(self, path: str = "") -> list[dict[str, Any]]:
        return self.sandbox.list_files(path)

    def close(self) -> None:
        """Nothing: the sandbox belongs to whoever made it."""


def views(sandbox: Any) -> tuple[SandboxView, SandboxView]:
    """(read-only view, writable view) of one sandbox, sharing one gate."""
    gate = ModeGate()
    return SandboxView(sandbox, True, gate), SandboxView(sandbox, False, gate)
