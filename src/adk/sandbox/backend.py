"""The agent's sandbox and workspace as a deepagents backend, so deepagents' own `execute` tool runs commands there.

* a workspace and a sandbox: the file tools work on the folder on the host (`WorkspaceBackend`), commands run in the
  sandbox, which mounts that same folder;
* a sandbox alone: the file tools go through the sandbox's file calls (`RemoteFiles`), for a workspace that lives on
  the sandbox's side (a central sandbox service);
* a workspace alone: the file tools work on the folder; there is no `execute`.

Every command is an `exec.start` / `exec.end` event (exit code, duration, a redacted output preview) and, below capture
"metadata", `exec.output` events while it runs (redacted, at most one a second). `execute` requires `sandbox:exec`.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from deepagents.backends import CompositeBackend, StateBackend
from deepagents.backends.protocol import (ExecuteResponse, FileDownloadResponse, FileUploadResponse, LsResult,
                                          ReadResult, SandboxBackendProtocol)
from deepagents.backends.sandbox import BaseSandbox
from deepagents.backends.utils import slice_read_response

from .. import workspace as ws
from ..redaction import redact_text
from .base import SandboxError, shape_output

OUTPUT_EVENT_CHARS = 4000
OUTPUT_EVERY_SECONDS = 1.0
#: deepagents' file tools: the note maps their paths to the sandbox's only when the role has one of them
FILE_TOOLS = ("ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep")


class _Streamer:
    """Collects a running command's output on the worker thread; emits `exec.output` on the event loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop, telemetry: Any, sandbox_id: str) -> None:
        self.loop, self.telemetry, self.sandbox_id = loop, telemetry, sandbox_id
        self.buf: list[str] = []
        self.size = 0
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def __call__(self, text: str) -> None:
        with self.lock:
            self.buf.append(text)
            self.size += len(text)
            if self.size < OUTPUT_EVENT_CHARS and time.monotonic() - self.last < OUTPUT_EVERY_SECONDS:
                return
            chunk = self._take()
        self.loop.call_soon_threadsafe(self._emit, chunk)

    def _take(self) -> str:
        chunk, self.buf, self.size, self.last = "".join(self.buf), [], 0, time.monotonic()
        return chunk

    def _emit(self, chunk: str) -> None:
        if chunk:
            self.telemetry.emit("exec.output", sandbox=self.sandbox_id, text=redact_text(chunk)[-OUTPUT_EVENT_CHARS:])

    def flush(self) -> None:
        with self.lock:
            chunk = self._take()
        self._emit(chunk)


class _Executes:
    """`execute` / `aexecute` / `id` for deepagents, on an ADK `Sandbox`."""

    sandbox: Any
    ctx: Any
    default_timeout: int
    max_timeout: int

    def _bind(self, sandbox: Any, ctx: Any, default_timeout: int, max_timeout: int) -> None:
        self.sandbox, self.ctx = sandbox, ctx
        self.default_timeout, self.max_timeout = default_timeout, max_timeout

    @property
    def id(self) -> str:
        return str(self.sandbox.id)

    def _timeout(self, timeout: int | None) -> int:
        return max(1, min(int(timeout) if timeout else self.default_timeout, self.max_timeout))

    def _response(self, result: Any) -> ExecuteResponse:
        output, truncated = result.output, bool(result.truncated)
        shape = getattr(getattr(self.ctx, "spec", None), "exec_output", None)
        if shape is not None:  # `exec_output`: head, failure lines, tail, a cap; the exit code is added after it
            shaped = shape_output(output, **shape.model_dump())
            truncated = truncated or shaped != output
            output = shaped
        output += f"\n[timed out after {result.seconds:.0f} s]" if result.timed_out else ""
        return ExecuteResponse(output=output, exit_code=result.code, truncated=truncated)

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        try:
            return self._response(self.sandbox.exec(command, timeout=self._timeout(timeout)))
        except (SandboxError, OSError) as e:
            return ExecuteResponse(output=f"The sandbox could not run the command: {e}", exit_code=None)

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:  # noqa: ASYNC109
        seconds = self._timeout(timeout)
        telemetry = getattr(self.ctx, "telemetry", None)
        show = getattr(self.ctx, "capture", "metadata") != "metadata"
        if telemetry is None:
            return await asyncio.to_thread(self.execute, command, timeout=seconds)
        from ..telemetry import preview

        telemetry.emit("exec.start", sandbox=self.id, timeout_s=seconds, **({"command": preview(command)} if show else {}))
        streamer = _Streamer(asyncio.get_running_loop(), telemetry, self.id) if show else None
        started = time.time()
        try:
            result = await asyncio.to_thread(self.sandbox.exec, command, timeout=seconds, on_output=streamer)
        except (SandboxError, OSError) as e:
            telemetry.emit("exec.end", sandbox=self.id, status="error", duration_ms=int((time.time() - started) * 1000),
                           error=f"{type(e).__name__}: {e}"[:300])
            return ExecuteResponse(output=f"The sandbox could not run the command: {e}", exit_code=None)
        if streamer:
            streamer.flush()
        data: dict[str, Any] = {"sandbox": self.id, "status": "timeout" if result.timed_out else "ok",
                                "exit_code": result.code, "duration_ms": int(result.seconds * 1000),
                                "size_chars": len(result.output), "truncated": bool(result.truncated)}
        if show:
            data["output_preview"] = preview(result.output[-2000:])
        telemetry.emit("exec.end", **data)
        return self._response(result)


class SandboxedWorkspace(_Executes, ws.WorkspaceBackend, SandboxBackendProtocol):
    """The workspace folder on the host for the file tools; commands in the sandbox that mounts it."""

    def __init__(self, sandbox: Any, ctx: Any, root: Any, *, default_timeout: int = 600, max_timeout: int = 1800,
                 **workspace: Any) -> None:
        ws.WorkspaceBackend.__init__(self, root, **workspace)
        self._bind(sandbox, ctx, default_timeout, max_timeout)


class RemoteFiles(_Executes, BaseSandbox):
    """No folder on the host: the file tools use the sandbox's own file calls (read, write, list); grep and glob run as
    commands in the sandbox. Paths are checked the same way (`..`, links, protected paths, size)."""

    def __init__(self, sandbox: Any, ctx: Any, *, default_timeout: int = 600, max_timeout: int = 1800,
                 read_only: bool = False, protect: Any = (".git",), max_file_bytes: int = ws.MAX_FILE_BYTES,
                 allow_git: bool = False) -> None:
        self._bind(sandbox, ctx, default_timeout, max_timeout)
        self.read_only, self.protect, self.max_file_bytes = read_only, list(protect), max_file_bytes
        self.allow_git = allow_git

    def _refusal(self, path: str, size: int = 0) -> str | None:
        try:
            ws.parts_of(path)
        except ws.PathRefused as e:
            return str(e)
        if self.read_only or getattr(self.sandbox, "readonly", False):
            return f"the workspace is read-only: {path} was not written"
        if ws.protected(path, self.protect, allow_git=self.allow_git):
            return f"{path} is protected and is never written"
        if self.max_file_bytes and size > self.max_file_bytes:
            return f"{path} would be too big (the cap is {self.max_file_bytes} bytes)"
        return None

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        out = []
        for path, data in files:
            if self._refusal(path, len(data)):
                out.append(FileUploadResponse(path=path, error="permission_denied"))
                continue
            try:
                self.sandbox.write_file(path, data)
                out.append(FileUploadResponse(path=path, error=None))
            except (OSError, SandboxError):
                out.append(FileUploadResponse(path=path, error="permission_denied"))
        return out

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        out = []
        for path in paths:
            try:
                data = self.sandbox.read_file(path)
                if self.max_file_bytes and len(data) > self.max_file_bytes:
                    raise ws.PathRefused("too big")
                out.append(FileDownloadResponse(path=path, content=data, error=None))
            except FileNotFoundError:
                out.append(FileDownloadResponse(path=path, content=None, error="file_not_found"))
            except (OSError, SandboxError):
                out.append(FileDownloadResponse(path=path, content=None, error="permission_denied"))
        return out

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        got = self.download_files([file_path])[0]
        if got.error or got.content is None:
            return ReadResult(error=f"Error reading file '{file_path}': {got.error}")
        from deepagents.backends.protocol import FileData

        text = got.content.decode("utf-8", errors="replace")
        return slice_read_response(FileData(content=text, encoding="utf-8"), offset, limit)

    def ls(self, path: str) -> LsResult:
        try:
            entries = self.sandbox.list_files(path)
        except (OSError, SandboxError) as e:
            return LsResult(error=f"Error listing '{path}': {e}")
        base = "/" + "/".join(ws.parts_of(path))
        base = base.rstrip("/")
        return LsResult(entries=[{"path": f"{base}/{e['name']}" + ("/" if e["type"] == "dir" else ""),
                                  "is_dir": e["type"] == "dir", "size": e.get("size", 0)}
                                 for e in entries if e["type"] in ("file", "dir")])

    def write(self, file_path: str, content: str) -> Any:
        from deepagents.backends.protocol import WriteResult

        refused = self._refusal(file_path, len(content.encode("utf-8")))
        if refused:
            return WriteResult(error=refused)
        got = self.upload_files([(file_path, content.encode("utf-8"))])[0]
        return WriteResult(error=f"Error writing file '{file_path}': {got.error}") if got.error else WriteResult(path=file_path)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> Any:
        from deepagents.backends.protocol import EditResult

        refused = self._refusal(file_path)
        if refused:
            return EditResult(error=refused)
        got = self.download_files([file_path])[0]
        if got.error or got.content is None:
            return EditResult(error=f"Error: file '{file_path}' not found")
        text = got.content.decode("utf-8", errors="replace")
        count = text.count(old_string)
        if count == 0:
            return EditResult(error=f"Error: string not found in file: '{old_string}'")
        if count > 1 and not replace_all:
            return EditResult(error=f"Error: string '{old_string}' appears {count} times in file. Use replace_all=True "
                                    "to replace all instances, or provide a more specific string with surrounding context.")
        new = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        written = self.write(file_path, new)
        if written.error:
            return EditResult(error=written.error)
        return EditResult(path=file_path, occurrences=count if replace_all else 1)

    # BaseSandbox's async versions run shell scripts; these go through the file calls above instead
    async def als(self, path: str) -> LsResult:
        return await asyncio.to_thread(self.ls, path)

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return await asyncio.to_thread(self.read, file_path, offset, limit)

    async def awrite(self, file_path: str, content: str) -> Any:
        return await asyncio.to_thread(self.write, file_path, content)

    async def aedit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> Any:
        return await asyncio.to_thread(self.edit, file_path, old_string, new_string, replace_all)

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return await asyncio.to_thread(self.upload_files, files)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return await asyncio.to_thread(self.download_files, paths)


def sandbox_note(sandbox: Any, offered: list[str] | None = None) -> str:
    """The system-prompt note about the sandbox, naming only the tools the agent has (`offered`, None: all of them).

    With `execute`: where commands start (the sandbox's `workdir`, the workspace root) and, only with file tools too,
    how their paths map there. Without `execute`: nothing, except that the files are read-only when they are."""
    has_exec = offered is None or "execute" in offered
    has_files = offered is None or any(t in offered for t in FILE_TOOLS)
    readonly = bool(getattr(sandbox, "readonly", False))
    if not has_exec:
        return "The workspace is read-only: the file tools cannot change it." if readonly and has_files else ""
    workdir = str(getattr(sandbox, "workdir", "") or "")
    where = f"`{workdir}`, the workspace root" if workdir else "the workspace root"
    parts = [f"Shell commands (the `execute` tool) run in a sandbox and start in {where}."]
    if has_files:
        parts.append("The file tools' paths start at that root: the file tool path `/src/a.py` is `src/a.py` in a "
                     "command" + (f" (`{workdir.rstrip('/')}/src/a.py`)" if workdir else "")
                     + "; there is no `/src` folder in the sandbox.")
    else:
        parts.append("Use paths relative to it.")
    parts.append("Its network is on." if getattr(sandbox, "network", False) else "It has no network.")
    if readonly:
        parts.append("Its workspace is read-only.")
    return " ".join(parts)


def workspace_backend(ctx: Any, backend: Any, base_dir: Any) -> tuple[Any, str]:
    """`compile._backend`'s result with the spec's workspace and the agent's sandbox in it: (backend, prompt note).
    Nothing changes, and the note is empty, when neither is set."""
    spec = ctx.spec
    sandbox = spec.bound_sandbox()
    wspec = spec.workspace
    if wspec is None and sandbox is None:
        return backend, ""
    timeouts = {"default_timeout": spec.sandbox.timeout if spec.sandbox else 600,
                "max_timeout": spec.sandbox.max_timeout if spec.sandbox else 1800}
    options: dict[str, Any] = ({"protect": wspec.protect, "max_file_bytes": wspec.max_file_bytes,
                                "allow_git": wspec.allow_git} if wspec else {})
    # a read-only sandbox makes the file tools read-only too: the host must not write what the sandbox may not
    options["read_only"] = bool((wspec and wspec.read_only) or (spec.sandbox and spec.sandbox.read_only)
                                or getattr(sandbox, "readonly", False))
    if wspec is not None:
        root = ws.resolve_root(wspec.path, base_dir)
        default: Any = (SandboxedWorkspace(sandbox, ctx, root, **timeouts, **options) if sandbox is not None
                        else ws.WorkspaceBackend(root, **options))
    else:
        default = RemoteFiles(sandbox, ctx, **timeouts, **options)
    routes = dict(getattr(backend, "routes", None) or {})
    routes[ws.SCRATCH] = StateBackend()  # deepagents' offloads stay in state, never in the folder
    composite = CompositeBackend(default=default, routes=routes, artifacts_root=ws.SCRATCH.rstrip("/"))
    return composite, sandbox_note(sandbox, spec.surface.offered) if sandbox is not None else ""
