"""A2A Agent Card — the discovery document served at the well-known path.

The card advertises a Master as an A2A peer: who it is, where to reach it, and
what *skills* it can perform (one per sub-agent it can delegate to, plus any
entries from its skill registry). An external A2A client reads this to decide
whether — and how — to send a Task.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List

from ..agent.subagent import slug

#: Where the card is published, per the A2A spec.
WELL_KNOWN_PATH = "/.well-known/agent.json"

PROTOCOL_VERSION = "0.2.0"


@dataclass
class AgentSkill:
    id: str
    name: str
    description: str
    tags: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "description": self.description, "tags": self.tags}


@dataclass
class AgentCard:
    name: str
    description: str
    url: str = ""
    version: str = "0.1.0"
    capabilities: dict = field(default_factory=lambda: {"streaming": True, "pushNotifications": False})
    default_input_modes: List[str] = field(default_factory=lambda: ["text/plain"])
    default_output_modes: List[str] = field(default_factory=lambda: ["text/plain"])
    skills: List[AgentSkill] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "name": self.name,
            "description": self.description,
            "url": self.url,
            "version": self.version,
            "capabilities": self.capabilities,
            "defaultInputModes": self.default_input_modes,
            "defaultOutputModes": self.default_output_modes,
            "skills": [s.to_dict() for s in self.skills],
        }


def build_agent_card(master: Any, *, url: str = "", version: str = "0.1.0") -> AgentCard:
    """Derive a card from a Master: one skill per delegable sub-agent + registry."""
    skills: List[AgentSkill] = []
    for sub in getattr(master, "sub_agents", []):
        skills.append(
            AgentSkill(
                id=slug(sub.name),
                name=sub.name,
                description=getattr(sub, "system_prompt", "") or f"Delegate a task to '{sub.name}'.",
                tags=["delegation"],
            )
        )
    registry = getattr(master, "skills", None)
    if registry is not None:
        for sk in getattr(registry, "all", lambda: [])():
            skills.append(
                AgentSkill(
                    id=slug(sk.name), name=sk.name, description=sk.description, tags=["skill"]
                )
            )
    return AgentCard(
        name=master.name,
        description=getattr(master, "system_prompt", "") or f"RemADK Master '{master.name}'.",
        url=url,
        version=version,
        skills=skills,
    )
