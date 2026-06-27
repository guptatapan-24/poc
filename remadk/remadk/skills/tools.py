"""The lazy ``use_skill`` tool — fetch a playbook body on demand."""

from __future__ import annotations

from ..tools.base import RemTool, ToolResult, tool
from .registry import SkillRegistry


def use_skill_tool(registry: SkillRegistry) -> RemTool:
    """Build a ``use_skill`` tool bound to ``registry`` (lazy body load)."""

    @tool(
        name="use_skill",
        description="Load a named skill's full playbook before doing that kind of work.",
    )
    def use_skill(name: str) -> ToolResult:
        skill = registry.get(name)
        if skill is None:
            avail = ", ".join(registry.names()) or "(none)"
            return ToolResult.error(f"No skill named {name!r}. Available: {avail}")
        return ToolResult.success(skill.body or skill.description, skill=name)

    return use_skill
