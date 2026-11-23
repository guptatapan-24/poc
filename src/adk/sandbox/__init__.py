"""Sandboxed execution for agents. See docs/sandbox.md.

`Agent(..., sandbox=DockerSandbox(...))`, or `[sandbox]` in the spec, gives the agent deepagents' `execute` tool, run in
that sandbox (permission `sandbox:exec`), and, when the backend lets the agent switch its network, a `sandbox_network`
tool (permission `net:allow`, always behind a person's yes).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from .base import ExecResult, Sandbox, SandboxError, SandboxRefused, supports_network
from .docker import DockerConfig, DockerSandbox
from .http import HttpSandbox
from .view import ModeGate, SandboxView, views

EXEC_PERMISSION = "sandbox:exec"
NETWORK_PERMISSION = "net:allow"
NETWORK_TOOL = "sandbox_network"

__all__ = ["DockerConfig", "DockerSandbox", "EXEC_PERMISSION", "ExecResult", "HttpSandbox", "ModeGate",
           "NETWORK_PERMISSION", "Sandbox", "SandboxError", "SandboxRefused", "SandboxView", "from_spec", "network_tool",
           "views"]


def default_name(agent: str) -> str:
    return ("adk-" + agent)[:63]


def from_spec(spec: Any, base_dir: Path) -> Any:
    """The sandbox a spec's `[sandbox]` declares, not started yet; None without one."""
    s = spec.sandbox
    if s is None:
        return None
    name = s.name or default_name(spec.name)
    if s.backend == "docker":
        if spec.workspace is None:
            raise ConfigError("[sandbox] backend 'docker' mounts the agent's workspace: set `workspace` too.")
        w = spec.workspace
        root = w.path if Path(w.path).is_absolute() else str(base_dir / w.path)
        config = DockerConfig(image=s.image or "", memory=s.memory, cpus=s.cpus, pids=s.pids, network=s.network,
                              read_only=s.read_only or w.read_only, max_containers=s.max_containers, user=s.user,
                              env=dict(s.env), volumes=dict(s.volumes), protect=list(w.protect), allow_git=w.allow_git,
                              max_file_bytes=w.max_file_bytes, pull=s.pull)
        return DockerSandbox(name, root, config)
    url = s.url or (os.environ.get(s.url_env, "") if s.url_env else "")
    if not url:
        raise ConfigError(f"[sandbox] backend 'http' needs a URL: set `url`, or the env var {s.url_env}.")
    key = os.environ.get(s.key_env or "", "")
    if not key:
        raise ConfigError(f"[sandbox] backend 'http': the env var {s.key_env} with the client key is not set.")
    act_as = os.environ.get(s.act_as_env, "") if s.act_as_env else None
    return HttpSandbox(url, name, s.remote_workspace or "", key=key, act_as=act_as or None, image=s.image,
                       idle_seconds=s.idle_seconds, read_only=s.read_only)


def network_tool(sandbox: Any) -> Any:
    """`sandbox_network(reason)`: switches the sandbox's network on after a person's yes (`net:allow`)."""
    from ..authz import needs_approval, requires
    from ..compile import as_tool

    @needs_approval
    @requires(NETWORK_PERMISSION)
    def sandbox_network(reason: str) -> str:
        """Ask a person to switch the sandbox's network on, for example to install dependencies. Say why. The
        workspace is kept; the sandbox restarts with network."""
        sandbox.ensure(network=True)
        return "The sandbox now has network access. Do what you needed it for, then carry on."

    sandbox_network.__name__ = NETWORK_TOOL
    return as_tool(sandbox_network)
