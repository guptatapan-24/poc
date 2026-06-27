import pytest
from langchain_core.messages import AIMessage

from remadk.agent.base import Agent
from remadk.tools import ToolContext


@pytest.mark.asyncio
async def test_reflection_adds_one_verify_pass(fm, tc):
    events: list = []
    # turn1: plain answer -> would END, reflection routes through verify -> agent
    # turn2: finish (the corrective pass).
    agent = Agent(
        "r",
        model=fm(AIMessage(content="draft"), tc("finish", {"summary": "final"}, "f")),
        reflection=True,
        mode="loop",
        max_steps=10,
    )
    ctx = ToolContext(emit=lambda e: events.append(e))
    state = await agent.ainvoke("go", ctx=ctx)
    assert state["reflected"] is True
    assert any(e.get("type") == "reflection" for e in events)
    assert state["final_summary"] == "final"
    assert state["steps"] == 2  # draft turn + corrective finish turn


@pytest.mark.asyncio
async def test_reflection_capped_at_one_pass(fm):
    # Model only ever gives plain answers; reflection must not loop forever.
    agent = Agent("r", model=fm(AIMessage(content="same")), reflection=True, mode="loop", max_steps=20)
    state = await agent.ainvoke("go")
    assert state["reflected"] is True
    assert state["steps"] == 2  # one reflection pass only, then END


@pytest.mark.asyncio
async def test_no_reflection_ends_immediately(fm):
    agent = Agent("r", model=fm(AIMessage(content="done")), reflection=False)
    state = await agent.ainvoke("go")
    assert state["steps"] == 1
    assert not state.get("reflected")
