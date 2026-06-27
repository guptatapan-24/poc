import pytest
from langchain_core.messages import AIMessage, SystemMessage

from remadk import Agent
from remadk.memory.base import Episode
from remadk.skills import (
    Skill,
    SkillAutogen,
    SkillRegistry,
    export_agentskill,
    import_agentskill,
    parse_skill_markdown,
)
from remadk.skills.tools import use_skill_tool

SAMPLE = """---
name: deploy-fastapi
description: Deploy a FastAPI backend to a VPS.
when_to_use: When shipping a Python API to a server.
version: 2.0.0
author: rem
---

1. Build the image.
2. Push and run with uvicorn behind nginx.
"""


def test_parse_and_export_roundtrip():
    skill = parse_skill_markdown(SAMPLE)
    assert skill.name == "deploy-fastapi"
    assert skill.description.startswith("Deploy a FastAPI")
    assert skill.version == "2.0.0"
    assert skill.metadata["author"] == "rem"
    assert "uvicorn" in skill.body
    # round-trips back to parseable markdown
    again = parse_skill_markdown(export_agentskill(skill))
    assert again.name == skill.name
    assert again.body == skill.body


def test_import_from_string():
    skill = import_agentskill(SAMPLE)
    assert skill.name == "deploy-fastapi"


def test_missing_name_rejected():
    with pytest.raises(ValueError):
        parse_skill_markdown("---\ndescription: no name\n---\nbody")


def test_catalog_is_lean_no_body():
    reg = SkillRegistry([parse_skill_markdown(SAMPLE)])
    cat = reg.catalog()
    assert "deploy-fastapi" in cat
    assert "Deploy a FastAPI backend" in cat
    assert "uvicorn" not in cat  # body never in the catalog (lazy load)


def test_load_dir(tmp_path):
    (tmp_path / "a.md").write_text(SAMPLE, encoding="utf-8")
    (tmp_path / "bad.md").write_text("not a skill", encoding="utf-8")
    reg = SkillRegistry()
    n = reg.load_dir(tmp_path)
    assert n == 1 and reg.get("deploy-fastapi") is not None


def test_use_skill_tool_loads_body_and_errors():
    reg = SkillRegistry([parse_skill_markdown(SAMPLE)])
    tool = use_skill_tool(reg)
    ok = tool.invoke(__import__("remadk").ToolContext(), {"name": "deploy-fastapi"})
    assert "uvicorn" in ok.content
    miss = tool.invoke(__import__("remadk").ToolContext(), {"name": "nope"})
    assert miss.ok is False


def test_autogen_distills_and_thresholds(fm):
    model = fm(AIMessage(content=SAMPLE))
    gen = SkillAutogen(model, min_steps=3)
    # too-short / failed episodes do not generate
    assert gen.from_episode(Episode(goal="g", steps=1, success=True)) is None
    assert gen.from_episode(Episode(goal="g", steps=9, success=False)) is None
    # qualifying episode distils a skill
    skill = gen.from_episode(Episode(goal="ship api", steps=5, success=True))
    assert skill is not None and skill.name == "deploy-fastapi"


def test_autogen_maybe_generate_registers(fm):
    reg = SkillRegistry()
    gen = SkillAutogen(fm(AIMessage(content=SAMPLE)), min_steps=2)
    gen.maybe_generate(Episode(goal="g", steps=4, success=True), reg)
    assert reg.get("deploy-fastapi") is not None


@pytest.mark.asyncio
async def test_agent_injects_catalog_and_exposes_use_skill(fm, tc):
    reg = SkillRegistry([parse_skill_markdown(SAMPLE)])
    seen: list = []

    class Recorder:
        def bind_tools(self, *a, **k):
            return self

        def invoke(self, messages):
            seen.append(messages)
            return AIMessage(content="", tool_calls=[{"name": "finish", "args": {"summary": "ok"}, "id": "z"}])

    agent = Agent("builder", model=Recorder(), mode="single_shot", skills=reg)
    assert "use_skill" in agent.build_registry().names()
    await agent.ainvoke("deploy my api")
    blob = " ".join(
        m.content for m in seen[0] if isinstance(m, SystemMessage) and isinstance(m.content, str)
    )
    assert "AVAILABLE SKILLS" in blob and "deploy-fastapi" in blob


@pytest.mark.asyncio
async def test_agent_autogen_after_successful_run(fm, tc):
    reg = SkillRegistry()
    gen = SkillAutogen(fm(AIMessage(content=SAMPLE)), min_steps=1)
    agent = Agent(
        "builder",
        model=fm(tc("finish", {"summary": "shipped"}, "z")),
        mode="single_shot",
        skills=reg,
        autogen=gen,
    )
    await agent.ainvoke("deploy a fastapi service")
    assert reg.get("deploy-fastapi") is not None  # skill distilled + registered
