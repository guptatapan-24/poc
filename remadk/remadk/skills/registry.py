"""Skill library — markdown playbooks, lean catalog, lazy load.

A skill is a named playbook (``name`` + ``description`` + ``body``). The model
only ever sees the **catalog** (name + one-line description — token-lean); the
full ``body`` is fetched on demand via the ``use_skill`` tool. This keeps prompt
cost flat no matter how big the library grows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class Skill:
    """A reusable playbook. Mirrors the agentskills.io shape (frontmatter + body)."""

    name: str
    description: str
    body: str = ""
    when_to_use: str = ""
    version: str = "1.0.0"
    license: Optional[str] = None
    metadata: Dict[str, str] = field(default_factory=dict)

    def catalog_line(self) -> str:
        desc = self.description or self.when_to_use
        return f"- {self.name}: {desc}"


class SkillRegistry:
    def __init__(self, skills: Optional[List[Skill]] = None) -> None:
        self._skills: Dict[str, Skill] = {}
        for s in skills or []:
            self.register(s)

    def register(self, skill: Skill) -> None:
        if not skill.name:
            raise ValueError("skill missing name")
        self._skills[skill.name] = skill

    def get(self, name: str) -> Optional[Skill]:
        return self._skills.get(name)

    def names(self) -> List[str]:
        return list(self._skills)

    def all(self) -> List[Skill]:
        return list(self._skills.values())

    def catalog(self) -> str:
        """Lean catalog block for the system prompt (empty when no skills)."""
        if not self._skills:
            return ""
        lines = "\n".join(s.catalog_line() for s in self._skills.values())
        return (
            "[AVAILABLE SKILLS]\n"
            "Call use_skill(name) to load a playbook before doing that kind of work.\n"
            f"{lines}"
        )

    def load_dir(self, path: str | Path) -> int:
        """Load every ``*.md`` skill file under ``path`` (recursive). Returns count."""
        from .agentskills import parse_skill_markdown

        base = Path(path)
        count = 0
        for f in sorted(base.rglob("*.md")):
            try:
                self.register(parse_skill_markdown(f.read_text(encoding="utf-8")))
                count += 1
            except Exception:  # noqa: BLE001 — a malformed file shouldn't abort the load
                continue
        return count

    def __len__(self) -> int:
        return len(self._skills)
