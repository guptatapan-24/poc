"""A central sandbox service as the sandbox, over its REST contract. Network reach and the runtime are the service's.

The contract (all under `{base_url}/api/v1/sandboxes/{ref}`, `Authorization: Bearer <client key>`, and optionally a
header naming the person the call acts for, so their own limits and audit apply):

    PUT    {ref}                 ensure: start or reuse -> the lease (429 when a limit refuses)
    POST   {ref}/exec            run {command, cwd, tag} -> NDJSON lines: started, output..., timeout?, exit | error
    POST   {ref}/kill            {tag}: kill what that exec started
    POST   {ref}/touch           activity without a command
    DELETE {ref}                 stop it (the service keeps its workspace)
    GET    {ref}/files/list      ?path=            -> {entries: [{name, type, size, ...}], truncated}
    GET    {ref}/files/content   ?path=            -> bytes
    PUT    {ref}/files/content   ?path=&parents=   body = bytes

`ref` is the caller's own handle for the sandbox (one live sandbox per ref). `workspace` is the folder the service
mounts, as the service sees it. The key comes from the host (or an environment variable named in the spec), is never
put in a spec, and is masked in everything ADK records.
"""

from __future__ import annotations

import json
import re
import shlex
import time
import uuid
from typing import Any, Callable
from urllib.parse import quote

import httpx

from .. import redaction
from ..workspace import PathRefused, parts_of
from .base import ExecResult, SandboxError, SandboxRefused, keep
from .docker import KILLED

PREFIX = "/api/v1/sandboxes"
ACT_AS_HEADER = "X-CS-Act-As"
SHELL = 'if command -v bash >/dev/null 2>&1; then exec bash -c "$1"; else exec sh -c "$1"; fi'
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
TYPES = {"file": "file", "dir": "dir", "symlink": "link", "link": "link"}


class HttpSandbox:
    """`HttpSandbox("https://sandboxes.example", "agent-42", "/workspaces/agent-42", key=...)`."""

    network_switch = False  # the service decides what a sandbox may reach

    def __init__(self, base_url: str, ref: str, workspace: str, *, key: str, act_as: str | None = None,
                 image: str | None = None, idle_seconds: int | None = None, act_as_header: str = ACT_AS_HEADER,
                 read_only: bool = False, client: httpx.Client | None = None, prefix: str = PREFIX) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        if not REF.match(ref):
            raise ValueError(f"ref {ref!r}: letters, digits, '.', '_', ':' and '-', up to 200 characters")
        if not workspace.startswith("/"):
            raise ValueError("workspace is the folder as the service sees it: an absolute path")
        if not key:
            raise ValueError("a client key is required")
        redaction.add_values([key])
        self.base = base_url.rstrip("/") + prefix
        self.ref = ref
        self.workspace = workspace.rstrip("/") or "/"
        self.image = image
        self.idle_seconds = idle_seconds
        self._headers = {"Authorization": f"Bearer {key}"}
        if act_as:
            self._headers[act_as_header] = act_as
        self.http = client or httpx.Client(timeout=httpx.Timeout(30, read=None))
        self.network = False
        self.readonly = read_only
        self.lease: dict[str, Any] | None = None

    def __repr__(self) -> str:  # never the key
        return f"HttpSandbox(ref={self.ref!r}, workspace={self.workspace!r})"

    @property
    def id(self) -> str:
        return self.ref

    @property
    def workdir(self) -> str:
        """Where commands start: the workspace folder as the service sees it."""
        return self.workspace

    def url(self, suffix: str = "") -> str:
        return f"{self.base}/{quote(self.ref, safe='')}{suffix}"

    @staticmethod
    def _fail(res: httpx.Response, what: str) -> None:
        if res.status_code < 400:
            return
        body = redaction.redact_text(res.text[:300])
        if res.status_code in (403, 429):
            raise SandboxRefused(f"The sandbox service refused to {what} (HTTP {res.status_code}): {body}")
        raise SandboxError(f"The sandbox service could not {what} (HTTP {res.status_code}): {body}")

    # ---- lifecycle -----------------------------------------------------------------------------------------
    def ensure(self, *, readonly: bool | None = None, network: bool | None = None) -> None:
        if network:
            raise SandboxRefused("This sandbox's network reach is decided by the sandbox service, not by the agent.")
        if readonly is not None:
            self.readonly = readonly
        if self.lease:
            return
        body: dict[str, Any] = {"workspace": self.workspace}
        if self.image:
            body["image"] = self.image
        if self.idle_seconds:
            body["idle_seconds"] = self.idle_seconds
        res = self.http.put(self.url(), json=body, headers=self._headers)
        self._fail(res, "start a sandbox")
        self.lease = res.json()

    def touch(self) -> bool:
        res = self.http.post(self.url("/touch"), headers=self._headers)
        self._fail(res, "keep the sandbox awake")
        return bool(res.json().get("live"))

    def kill(self, tag: str) -> bool:
        res = self.http.post(self.url("/kill"), json={"tag": tag}, headers=self._headers)
        return res.status_code == 200 and bool(res.json().get("killed"))

    def close(self) -> None:
        if self.lease is None:
            return
        try:
            self.http.delete(self.url(), headers=self._headers)
        except httpx.HTTPError:
            pass
        finally:
            self.lease = None

    # ---- commands --------------------------------------------------------------------------------------------
    def exec(self, command: str, *, timeout: int = 600, on_output: Callable[[str], None] | None = None) -> ExecResult:
        self.ensure()
        timeout = max(1, int(timeout))
        tag = "adk-" + uuid.uuid4().hex[:12]
        wrapped = f"timeout -k 5 {timeout} sh -c {shlex.quote(SHELL)} adk {shlex.quote(command)}"
        body = {"command": wrapped, "cwd": self.workspace, "tag": tag}
        started, chunks, code, timed_out = time.time(), [], -1, False
        try:
            with self.http.stream("POST", self.url("/exec"), json=body, headers=self._headers,
                                  timeout=httpx.Timeout(30, read=timeout + 60)) as res:
                if res.status_code >= 400:
                    res.read()
                    if res.status_code == 404:
                        self.lease = None  # reaped: the next call starts it again
                    self._fail(res, "run the command")
                for line in res.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    kind = item.get("type")
                    if kind == "output":
                        data = str(item.get("data", ""))
                        chunks.append(data)
                        if on_output:
                            try:
                                on_output(data)
                            except Exception:  # noqa: BLE001 - a watcher never breaks the command
                                pass
                    elif kind == "timeout":
                        timed_out = True
                    elif kind == "exit":
                        code = int(item.get("code", -1))
                    elif kind == "error":
                        chunks.append(f"[sandbox error] {item.get('message')}\n")
        except httpx.ReadTimeout:
            self.kill(tag)
            timed_out = True
        output, truncated = keep("".join(chunks))
        seconds = round(time.time() - started, 2)
        timed_out = timed_out or code == 124 or (code in KILLED and seconds >= timeout)
        return ExecResult(code=code, output=output, seconds=seconds, timed_out=timed_out, truncated=truncated)

    # ---- files, through the service's file API -----------------------------------------------------------------
    @staticmethod
    def rel(path: str) -> str:
        return "/".join(parts_of(path))

    def read_file(self, path: str) -> bytes:
        self.ensure()
        res = self.http.get(self.url("/files/content"), params={"path": self.rel(path)}, headers=self._headers)
        if res.status_code == 404:
            raise FileNotFoundError(f"no such file: {path}")
        self._fail(res, f"read {path}")
        return res.content

    def write_file(self, path: str, data: bytes) -> None:
        if self.readonly:
            raise PathRefused(f"the sandbox is read-only: {path} was not written")
        if not parts_of(path):
            raise PathRefused("the workspace itself is not a file")
        self.ensure()
        res = self.http.put(self.url("/files/content"), params={"path": self.rel(path), "parents": "true"},
                            content=data, headers={**self._headers, "Content-Type": "application/octet-stream"})
        self._fail(res, f"write {path}")

    def list_files(self, path: str = "") -> list[dict[str, Any]]:
        self.ensure()
        res = self.http.get(self.url("/files/list"), params={"path": self.rel(path)}, headers=self._headers)
        if res.status_code == 404:
            raise FileNotFoundError(f"no such folder: {path or '/'}")
        self._fail(res, f"list {path or '/'}")
        return [{"name": e.get("name", ""), "type": TYPES.get(e.get("type"), "other"),
                 "size": int(e.get("size") or 0)} for e in res.json().get("entries", [])]
