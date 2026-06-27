"""Sub-agent catalog + agent-as-tool.

A :class:`SubAgentRegistry` holds the sub-agents available to a parent (Master or
a nested Agent). Each is exposed to the model as a ``delegate_to_<name>`` tool via
``delegation.delegate_tools_for`` — so delegation is just another tool call, and a
sub-agent may be in-process OR (later) a remote A2A peer behind the same surface.
"""

from __future__ import annotations

import re
from typing import Dict, List, TYPE_CHECKING

if TYPE_CHECKING:  # avoid import cycle at runtime
    from .base import Agent


def slug(name: str) -> str:
    """Normalise an agent name into a tool-name-safe slug."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", name.strip()).strip("_").lower()


class SubAgentRegistry:
    def __init__(self, agents: List["Agent"] | None = None) -> None:
        self._agents: Dict[str, "Agent"] = {}
        for a in agents or []:
            self.add(a)

    def add(self, agent: "Agent") -> None:
        key = slug(agent.name)
        if key in self._agents:
            raise ValueError(f"duplicate sub-agent slug: {key!r}")
        self._agents[key] = agent

    def get(self, key: str) -> "Agent | None":
        return self._agents.get(slug(key))

    def names(self) -> List[str]:
        return list(self._agents)

    def all(self) -> List["Agent"]:
        return list(self._agents.values())

    def __len__(self) -> int:
        return len(self._agents)
