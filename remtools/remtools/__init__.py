"""RemTools — optional, opt-in toolkits for RemADK agents.

Nothing is wired by default. Each agent only gets the toolkits it explicitly
allows::

    from remtools import register_remtools
    register_remtools(agent, allow=["codeexec", "files"], sandbox="/work/proj")

Toolkits:

- ``codeexec``      — folder-bound ``run_code`` / ``run_shell`` (stdlib only)
- ``docker_runner`` — hardened ``run_in_container`` (Docker if present, else falls
  back to ``codeexec``)
- ``files``         — sandbox-confined ``read_file`` / ``write_file`` / ``list_dir``
- ``search``        — sandbox-confined ``grep`` / ``find_files`` (stdlib only)
- ``browser``       — Playwright ``browse`` (needs ``remtools[browser]``)
- ``ssh``           — paramiko ``ssh_run`` (needs ``remtools[ssh]``; off unless allowed)

Allowing an unknown toolkit raises ``ValueError``; allowing a heavy toolkit whose
extra isn't installed raises a clear ``ImportError`` telling you what to install.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any, Callable, List, Optional

from .browser import browser_tools
from .codeexec import codeexec_tools
from .docker_runner import docker_runner_tools
from .files import files_tools
from .search import search_tools
from .ssh import ssh_tools

# Toolkits needing the sandbox root.
_SANDBOX_TOOLKITS: dict[str, Callable[[str], List[Any]]] = {
    "codeexec": codeexec_tools,
    "docker_runner": docker_runner_tools,
    "files": files_tools,
    "search": search_tools,
}
# Toolkits with no sandbox (network/remote); each may raise ImportError if its
# extra is missing.
_HOST_TOOLKITS: dict[str, Callable[[], List[Any]]] = {
    "browser": browser_tools,
    "ssh": ssh_tools,
}

_KNOWN = set(_SANDBOX_TOOLKITS) | set(_HOST_TOOLKITS)


def _slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", (name or "agent").strip()).strip("_").lower() or "agent"


def _resolve_sandbox(sandbox: Optional[str], agent: Any) -> str:
    if sandbox:
        return str(sandbox)
    root = Path(tempfile.gettempdir()) / "remtools" / _slug(getattr(agent, "name", "agent"))
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


def register_remtools(agent: Any, allow: List[str], *, sandbox: Optional[str] = None) -> Any:
    """Attach the allowed toolkits' tools to ``agent``. Opt-in only.

    ``agent`` must expose ``add_tools(tools)`` (RemADK ``Agent``/``Master`` do).
    ``sandbox`` is the folder the file/exec toolkits are confined to (defaults to a
    per-agent temp dir).
    """
    if not allow:
        return agent
    unknown = [name for name in allow if name not in _KNOWN]
    if unknown:
        raise ValueError(f"Unknown RemTools toolkit(s): {unknown}. Known: {sorted(_KNOWN)}")

    root = _resolve_sandbox(sandbox, agent)
    tools: List[Any] = []
    for name in allow:
        if name in _SANDBOX_TOOLKITS:
            tools.extend(_SANDBOX_TOOLKITS[name](root))
        else:
            tools.extend(_HOST_TOOLKITS[name]())  # may raise ImportError if extra absent
    agent.add_tools(tools)
    return agent


def available_toolkits() -> List[str]:
    return sorted(_KNOWN)


__all__ = ["register_remtools", "available_toolkits"]
