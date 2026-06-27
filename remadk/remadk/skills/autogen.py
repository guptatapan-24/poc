"""Auto-skill generation — distil a reusable playbook after a successful task.

After a complex task succeeds, ask the model to distil a portable skill
(name / when-to-use / body) in the agentskills.io format and persist it to the
library → lazy-loaded on later similar work. Runs inline or via the background
daemon (plan §4c / step 10).
"""

from __future__ import annotations

from typing import Any, List, Optional

from langchain_core.messages import HumanMessage, SystemMessage

from ..memory.base import Episode
from .agentskills import parse_skill_markdown
from .registry import Skill, SkillRegistry

# Kept short and structural (not a large templated prompt): the framework's own
# distillation instruction. Output MUST be a single agentskills.io SKILL.md.
_SYSTEM = (
    "You distil a reusable agent skill from a completed task. Output ONLY a single "
    "SKILL.md: a YAML frontmatter block (name: kebab-case, description: one line, "
    "when_to_use: one line) delimited by '---', then a concise markdown playbook of "
    "the steps that worked. No prose outside the SKILL.md."
)
_USER = "GOAL:\n{goal}\n\nWHAT WORKED (transcript / steps):\n{transcript}\n"


def _content_str(ai: Any) -> str:
    content = getattr(ai, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return str(content)


class SkillAutogen:
    """Model-driven skill distiller."""

    def __init__(self, model: Any, *, min_steps: int = 3) -> None:
        self._model = model
        self.min_steps = min_steps

    def distill(self, goal: str, transcript: str) -> Skill:
        ai = self._model.invoke(
            [SystemMessage(content=_SYSTEM), HumanMessage(content=_USER.format(goal=goal, transcript=transcript))]
        )
        return parse_skill_markdown(_content_str(ai))

    def from_episode(self, episode: Episode) -> Optional[Skill]:
        """Distil from a recorded episode if it qualifies (success + complex)."""
        if not episode.success or episode.steps < self.min_steps:
            return None
        transcript = (
            f"outcome: {episode.outcome}\n"
            f"steps: {episode.steps}\n"
            f"tools_used: {', '.join(episode.tools_used)}"
        )
        return self.distill(episode.goal, transcript)

    def maybe_generate(
        self, episode: Episode, registry: SkillRegistry
    ) -> Optional[Skill]:
        """Distil + register a skill when the episode qualifies; else no-op."""
        skill = self.from_episode(episode)
        if skill is not None:
            registry.register(skill)
        return skill
