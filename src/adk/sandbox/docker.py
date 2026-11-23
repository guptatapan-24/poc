"""A locked-down local container as the sandbox. The image is a parameter: ADK pulls it if missing, never builds one.

`docker run` with every capability dropped, `no-new-privileges`, memory / CPU / process caps, `--init`, network off
(`--network none`) unless switched on, `/tmp` as a small tmpfs, and the workspace folder bind-mounted at `/workspace`
(read-only on request). `protect` paths that exist in the workspace (default `.git`) are mounted read-only over
themselves, so nothing run inside can plant hooks or config that host tools would later obey. Each command runs under
`timeout` inside the container, so a timeout kills the command, not just the client.

One container per sandbox name. Starting replaces only a container of that same name; a cap (`max_containers`) on the
sandboxes of this machine that carry ADK's label refuses a new one instead of touching another's. Works with any
Docker-compatible CLI (`ADK_DOCKER` names it; default `docker` on PATH).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import workspace as ws
from .base import ExecResult, SandboxError, SandboxRefused, keep

LABEL = "adk.sandbox"
MOUNT = "/workspace"
#: bash when the image has it (models write bash), else POSIX sh. `$1` is the command.
SHELL = 'if command -v bash >/dev/null 2>&1; then exec bash -c "$1"; else exec sh -c "$1"; fi'
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
SIZE = re.compile(r"^\d+(\.\d+)?[bkmg]?$", re.I)
VANISHED = re.compile(r"No such (exec instance|container)|is not running|container .* not found", re.I)
#: GNU timeout exits 124; busybox reports the signal (143 TERM, 137 KILL), which an out-of-memory kill or the
#: command itself can also give: those count as a timeout only at the time limit.
KILLED = (137, 143)
GONE = "The sandbox container was removed while the command ran. Run it again: a new sandbox starts.\n"


def docker_binary() -> str:
    return os.environ.get("ADK_DOCKER") or shutil.which("docker") or "docker"


@dataclass
class DockerConfig:
    """How the container is started. Defaults are small on purpose."""

    image: str
    memory: str = "1g"
    cpus: str = "1"
    pids: int = 256
    tmp_size: str = "256m"
    network: bool = False
    read_only: bool = False
    max_containers: int = 3
    user: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    volumes: dict[str, str] = field(default_factory=dict)  # named volume -> path inside (e.g. /workspace/node_modules)
    protect: list[str] = field(default_factory=lambda: [".git"])
    allow_git: bool = False
    max_file_bytes: int = ws.MAX_FILE_BYTES
    pull: bool = True
    docker: str = field(default_factory=docker_binary)

    def __post_init__(self) -> None:
        if not self.image or any(c.isspace() for c in self.image) or self.image.startswith("-"):
            raise ValueError(f"not an image reference: {self.image!r}")
        for value, what in ((self.memory, "memory"), (self.tmp_size, "tmp_size")):
            if not SIZE.match(str(value)):
                raise ValueError(f"{what} must look like 512m or 2g, not {value!r}")
        if not re.match(r"^\d+(\.\d+)?$", str(self.cpus)):
            raise ValueError(f"cpus must be a number, not {self.cpus!r}")
        if self.pids <= 0 or self.max_containers <= 0:
            raise ValueError("pids and max_containers must be positive")
        for name, target in self.volumes.items():
            if not NAME.match(name) or not target.startswith("/") or ":" in target:
                raise ValueError(f"volume {name!r} -> {target!r}: a plain volume name and an absolute path inside")
        for key in self.env:
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
                raise ValueError(f"not an environment variable name: {key!r}")


class DockerSandbox:
    """`DockerSandbox("my-agent", "path/to/workspace", DockerConfig(image="python:3.12-slim"))`."""

    network_switch = True

    def __init__(self, name: str, workspace: str | Path, config: DockerConfig) -> None:
        if not NAME.match(name):
            raise ValueError(f"sandbox name {name!r}: letters, digits, '.', '_' and '-', up to 63 characters")
        self.name = name
        self.workspace = ws.resolve_root(workspace)
        self.cfg = config
        self.network = config.network
        self.readonly = config.read_only
        self.running = False
        self._lock = threading.Lock()

    @property
    def id(self) -> str:
        return self.name

    @property
    def workdir(self) -> str:
        """Where commands start inside the container: the workspace mount."""
        return MOUNT

    # ---- pure argv builders (unit-tested) ----------------------------------------------------------------
    @staticmethod
    def host_path(path: Path) -> str:
        return str(path).replace("\\", "/")

    def protected_mounts(self) -> list[tuple[Path, str]]:
        """(host path, path inside) of every `protect` entry that exists as a real file or folder."""
        out: list[tuple[Path, str]] = []
        real_root = Path(os.path.realpath(self.workspace))
        entries = [*self.cfg.protect, *(() if self.cfg.allow_git else ws.ALWAYS_PROTECTED)]
        for entry in entries:
            try:
                parts = ws.parts_of(entry)
                if not parts or any(c in "*?[" for c in entry):
                    continue
                full = ws.check(self.workspace, entry, must_exist=True)
            except (ws.PathRefused, FileNotFoundError):
                continue
            # the name as it is on disk (`.GIT` for an entry `.git` on a case-insensitive filesystem; 8.3 expanded):
            # a mount over the spelling of the entry would miss the real folder on a case-sensitive engine
            real = Path(os.path.realpath(full))
            try:
                rel = real.relative_to(real_root)
            except ValueError:
                continue
            item = (real, MOUNT + "/" + rel.as_posix())
            if item not in out:
                out.append(item)
        return out

    def run_argv(self, *, readonly: bool, network: bool) -> list[str]:
        ro = ":ro" if readonly else ""
        argv = [
            self.cfg.docker, "run", "-d", "--init", "--name", self.name,
            "--label", f"{LABEL}=true",
            "--network", "bridge" if network else "none",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--memory", self.cfg.memory, "--memory-swap", self.cfg.memory,
            "--cpus", str(self.cfg.cpus),
            "--pids-limit", str(self.cfg.pids),
            "--tmpfs", f"/tmp:rw,exec,size={self.cfg.tmp_size}",
            "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
        ]
        for key, value in self.cfg.env.items():
            argv += ["-e", f"{key}={value}"]
        if self.cfg.user:
            argv += ["--user", self.cfg.user]
        argv += ["-v", f"{self.host_path(self.workspace)}:{MOUNT}{ro}"]
        for name, target in self.cfg.volumes.items():
            argv += ["-v", f"{self.volume_name(name)}:{target}{ro}"]
        for host, inside in self.protected_mounts():
            argv += ["-v", f"{self.host_path(host)}:{inside}:ro"]
        argv += ["-w", MOUNT, "--entrypoint", "sleep", self.cfg.image, "infinity"]
        return argv

    def exec_argv(self, command: str, *, timeout: int) -> list[str]:
        # `timeout` inside the container: killing the client alone would leave the command running
        return [self.cfg.docker, "exec", "-w", MOUNT, self.name, "timeout", "-k", "5", str(int(timeout)),
                "sh", "-c", SHELL, "adk", command]

    def rm_argv(self) -> list[str]:
        return [self.cfg.docker, "rm", "-f", self.name]

    def volume_name(self, name: str) -> str:
        return f"{self.name}-{name}"

    # ---- lifecycle -----------------------------------------------------------------------------------------
    def _docker(self, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([self.cfg.docker, *args], capture_output=True, text=True, timeout=timeout,
                                  encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise SandboxError(f"No container CLI found ({self.cfg.docker}). Install one or set ADK_DOCKER.") from None
        except subprocess.TimeoutExpired:
            raise SandboxError(f"The container engine did not answer `{args[0]}` within {timeout} s.") from None

    def prepare_mount_points(self) -> None:
        """Volume targets inside the workspace are created on the host first: with the workspace bound read-only the
        engine cannot create them inside. A link or a file in their place is refused."""
        for target in self.cfg.volumes.values():
            if not target.startswith(MOUNT + "/"):
                continue
            rel = target[len(MOUNT) + 1:]
            full = ws.check(self.workspace, rel)
            if full.exists() and not full.is_dir():
                raise SandboxError(f"Refusing to start the sandbox: {rel} in the workspace is not a folder.")
            full.mkdir(parents=True, exist_ok=True)
            ws.check(self.workspace, rel, must_exist=True)

    def ensure(self, *, readonly: bool | None = None, network: bool | None = None) -> None:
        readonly = self.readonly if readonly is None else readonly
        network = self.network if network is None else network
        with self._lock:
            if self.running and readonly == self.readonly and network == self.network and self._alive():
                return
            if self._docker("version", "--format", "{{.Server.Version}}", timeout=30).returncode != 0:
                raise SandboxError("The container engine is not answering (`docker version` failed). Start it first.")
            self.prepare_mount_points()
            self._docker("rm", "-f", self.name)  # our own container only, current or stale
            others = [n for n in self._docker("ps", "-a", "--filter", f"label={LABEL}=true", "--format",
                                              "{{.Names}}").stdout.split() if n and n != self.name]
            if len(others) >= self.cfg.max_containers:
                raise SandboxRefused(f"{len(others)} sandboxes already run on this machine (the cap is "
                                     f"{self.cfg.max_containers}). Close one first.")
            if self._docker("image", "inspect", self.cfg.image).returncode != 0:
                if not self.cfg.pull:
                    raise SandboxError(f"Image {self.cfg.image} is not on this machine and pulling is off.")
                pulled = self._docker("pull", self.cfg.image, timeout=1800)
                if pulled.returncode != 0:
                    raise SandboxError(f"Could not pull {self.cfg.image}: {pulled.stderr.strip()[-500:]}")
            res = self._docker(*self.run_argv(readonly=readonly, network=network)[1:], timeout=180)
            if res.returncode != 0:
                raise SandboxError(f"Could not start the sandbox: {res.stderr.strip()[-800:]}")
            self.running, self.readonly, self.network = True, readonly, network

    def _alive(self) -> bool:
        res = self._docker("inspect", "-f", "{{.State.Running}}", self.name)
        return res.returncode == 0 and res.stdout.strip() == "true"

    def exec(self, command: str, *, timeout: int = 600, on_output: Callable[[str], None] | None = None) -> ExecResult:
        if not self.running:
            self.ensure()
        result = self._exec(command, timeout=max(1, int(timeout)), on_output=on_output)
        if result.code != 0 and VANISHED.search(result.output[-2000:]) and not self._alive():
            self.running = False  # the next call starts a fresh one
            return ExecResult(code=125, output=GONE, seconds=result.seconds)
        return result

    def _exec(self, command: str, *, timeout: int, on_output: Callable[[str], None] | None) -> ExecResult:
        started = time.time()
        proc = subprocess.Popen(self.exec_argv(command, timeout=timeout), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        chunks: list[str] = []
        size = 0

        def pump() -> None:
            nonlocal size
            assert proc.stdout is not None
            for line in proc.stdout:
                size += len(line)
                if size < 4 * 200_000:
                    chunks.append(line)
                if on_output:
                    try:
                        on_output(line)
                    except Exception:  # noqa: BLE001 - a watcher never breaks the command
                        pass

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        try:
            proc.wait(timeout=timeout + 30)
        except subprocess.TimeoutExpired:
            proc.kill()
        reader.join(timeout=5)
        code = proc.returncode if proc.returncode is not None else -9
        output, truncated = keep("".join(chunks))
        seconds = round(time.time() - started, 2)
        timed_out = code in (124, -9) or (code in KILLED and seconds >= timeout)
        return ExecResult(code=code, output=output, seconds=seconds, timed_out=timed_out, truncated=truncated)

    def close(self) -> None:
        try:
            subprocess.run(self.rm_argv(), capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
        self.running = False

    def purge(self) -> None:
        """Close, and remove this sandbox's named volumes too."""
        self.close()
        if self.cfg.volumes:
            try:
                subprocess.run([self.cfg.docker, "volume", "rm", "-f",
                                *(self.volume_name(n) for n in self.cfg.volumes)], capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass

    # ---- files: the workspace is a bind mount, so they are read on the host, through the workspace checks ----
    def _writable(self, path: str) -> None:
        if self.readonly:
            raise ws.PathRefused(f"the sandbox is read-only: {path} was not written")
        if ws.protected(path, self.cfg.protect, self.workspace, allow_git=self.cfg.allow_git):
            raise ws.PathRefused(f"{path} is protected and is never written")

    def read_file(self, path: str) -> bytes:
        return ws.read_bytes(self.workspace, path, limit=self.cfg.max_file_bytes)

    def write_file(self, path: str, data: bytes) -> None:
        self._writable(path)
        ws.write_bytes(self.workspace, path, data, limit=self.cfg.max_file_bytes)

    def list_files(self, path: str = "") -> list[dict[str, Any]]:
        return ws.list_dir(self.workspace, path)
