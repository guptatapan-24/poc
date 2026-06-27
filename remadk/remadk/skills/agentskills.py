"""agentskills.io interop — import/export skills as frontmatter + markdown.

Standard format (the SKILL.md shape used by agentskills.io / Claude skills)::

    ---
    name: deploy-fastapi
    description: How to deploy a FastAPI backend to a VPS.
    version: 1.0.0
    ---
    <markdown body / playbook>

Importing any community skill and exporting ours in the same format makes the
library portable and server-shareable.
"""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

import yaml

from .registry import Skill

_DELIM = "---"


def _split_frontmatter(text: str) -> Tuple[dict, str]:
    """Return (frontmatter dict, body). Tolerates a missing frontmatter block."""
    stripped = text.lstrip("﻿")  # tolerate BOM
    if not stripped.lstrip().startswith(_DELIM):
        return {}, text.strip()
    lines = stripped.splitlines()
    # find opening then closing delimiter
    start = next(i for i, ln in enumerate(lines) if ln.strip() == _DELIM)
    try:
        end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == _DELIM)
    except StopIteration:
        return {}, text.strip()
    fm_text = "\n".join(lines[start + 1 : end])
    body = "\n".join(lines[end + 1 :]).strip()
    fm = yaml.safe_load(fm_text) or {}
    if not isinstance(fm, dict):
        fm = {}
    return fm, body


def parse_skill_markdown(text: str) -> Skill:
    """Parse a SKILL.md string into a :class:`Skill`."""
    fm, body = _split_frontmatter(text)
    name = str(fm.get("name") or "").strip()
    if not name:
        raise ValueError("skill markdown missing 'name' in frontmatter")
    known = {"name", "description", "when_to_use", "version", "license"}
    metadata = {k: str(v) for k, v in fm.items() if k not in known}
    return Skill(
        name=name,
        description=str(fm.get("description", "")).strip(),
        when_to_use=str(fm.get("when_to_use", "")).strip(),
        body=body,
        version=str(fm.get("version", "1.0.0")),
        license=fm.get("license"),
        metadata=metadata,
    )


def to_skill_markdown(skill: Skill) -> str:
    """Serialise a :class:`Skill` back to the agentskills.io SKILL.md format."""
    fm: dict = {"name": skill.name, "description": skill.description}
    if skill.when_to_use:
        fm["when_to_use"] = skill.when_to_use
    fm["version"] = skill.version
    if skill.license:
        fm["license"] = skill.license
    fm.update(skill.metadata)
    front = yaml.safe_dump(fm, sort_keys=False, default_flow_style=False).strip()
    return f"{_DELIM}\n{front}\n{_DELIM}\n\n{skill.body}\n"


def import_agentskill(source: str | Path) -> Skill:
    """Import a skill from a file path or a raw markdown string."""
    p = Path(source) if isinstance(source, (str, Path)) else None
    if p is not None and len(str(source)) < 1024 and p.exists():
        return parse_skill_markdown(p.read_text(encoding="utf-8"))
    return parse_skill_markdown(str(source))


def export_agentskill(skill: Skill, path: str | Path | None = None) -> str:
    """Export a skill as SKILL.md text; also writes to ``path`` when given."""
    text = to_skill_markdown(skill)
    if path is not None:
        Path(path).write_text(text, encoding="utf-8")
    return text
