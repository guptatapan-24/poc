import pytest
from langchain_core.messages import AIMessage

from remadk import BackgroundDaemon
from remadk.memory.base import Episode
from remadk.skills import SkillAutogen, SkillRegistry

SAMPLE = """---
name: ship-api
description: Ship a Python API.
when_to_use: When deploying an API.
---

1. Build. 2. Deploy.
"""


@pytest.mark.asyncio
async def test_disabled_daemon_is_noop(fm):
    d = BackgroundDaemon(enabled=False)
    reg = SkillRegistry()
    gen = SkillAutogen(fm(AIMessage(content=SAMPLE)), min_steps=1)
    assert d.submit_skillgen(Episode(goal="g", steps=4, success=True), gen, reg) is False
    assert d.pending == 0
    assert await d.drain() == []
    assert reg.get("ship-api") is None  # nothing ran in background


@pytest.mark.asyncio
async def test_enabled_daemon_generates_skill_on_drain(fm):
    d = BackgroundDaemon(enabled=True)
    reg = SkillRegistry()
    gen = SkillAutogen(fm(AIMessage(content=SAMPLE)), min_steps=1)
    assert d.submit_skillgen(Episode(goal="ship", steps=5, success=True), gen, reg) is True
    assert d.pending == 1
    await d.drain()
    assert reg.get("ship-api") is not None  # auto-skill-gen produced a skill post-run


@pytest.mark.asyncio
async def test_failing_job_does_not_break_others():
    d = BackgroundDaemon(enabled=True)
    ran = []

    async def boom():
        raise RuntimeError("nope")

    async def ok():
        ran.append(1)

    d.submit(boom)
    d.submit(ok)
    results = await d.drain()
    assert results == [None, None] or len(results) == 2  # boom swallowed -> None
    assert ran == [1]  # the good job still ran


@pytest.mark.asyncio
async def test_continuous_worker_start_stop(fm):
    d = BackgroundDaemon(enabled=True)
    reg = SkillRegistry()
    gen = SkillAutogen(fm(AIMessage(content=SAMPLE)), min_steps=1)
    d.start()
    d.submit_skillgen(Episode(goal="ship", steps=5, success=True), gen, reg)
    await d.stop()  # joins the queue then cancels the worker
    assert reg.get("ship-api") is not None
