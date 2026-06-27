"""A2A — Agent-to-Agent interop (plan step 13).

Expose a Master as a remote peer (card + server + task lifecycle) and consume a
remote peer as a sub-agent (client + ``RemoteAgent``), all behind the existing
``delegate_to_<name>`` surface. Transport-agnostic core with an in-process
transport for offline use and an opt-in HTTP transport / pure-ASGI server.
"""

from __future__ import annotations

from .asgi import make_asgi_app
from .card import WELL_KNOWN_PATH, AgentCard, AgentSkill, build_agent_card
from .client import A2AClient, RemoteAgent
from .server import A2AError, A2AServer
from .task import Artifact, Task, TaskState, TaskStore
from .transport import HTTPTransport, InProcessTransport, run_sync

__all__ = [
    "A2AServer",
    "A2AError",
    "A2AClient",
    "RemoteAgent",
    "AgentCard",
    "AgentSkill",
    "build_agent_card",
    "WELL_KNOWN_PATH",
    "Task",
    "TaskState",
    "TaskStore",
    "Artifact",
    "InProcessTransport",
    "HTTPTransport",
    "make_asgi_app",
    "run_sync",
]
