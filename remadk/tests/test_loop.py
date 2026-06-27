import pytest
from langchain_core.messages import AIMessage

from remadk.agent.base import Agent
from remadk.tools import ToolContext, tool


@tool
def add(ctx, a: int, b: int) -> str:
    """add"""
    return str(a + b)


@tool
def always_fail(ctx) -> str:
    """fail"""
    raise RuntimeError("nope")


@pytest.mark.asyncio
async def test_loop_runs_tool_then_finishes(fm, tc):
    agent = Agent(
        "leaf",
        tools=[add],
        model=fm(
            tc("add", {"a": 2, "b": 3}, "1"),
            tc("finish", {"summary": "five"}, "2"),
            AIMessage(content="fallback"),
        ),
        mode="loop",
        max_steps=10,
    )
    state = await agent.ainvoke("go")
    assert state["finished"] is True
    assert state["final_summary"] == "five"
    assert state["steps"] == 2  # add turn + finish turn


@pytest.mark.asyncio
async def test_single_shot_one_turn(fm, tc):
    agent = Agent("ss", tools=[add], model=fm(tc("add", {"a": 1, "b": 1}, "x")), mode="single_shot")
    state = await agent.ainvoke("x")
    assert state["steps"] == 1  # never loops back


@pytest.mark.asyncio
async def test_no_progress_guard_terminates(fm, tc):
    # Every turn calls a tool that always errors -> guard ends the run.
    agent = Agent(
        "np",
        tools=[always_fail],
        model=fm(tc("always_fail", {}, "f")),  # repeats forever without the guard
        mode="loop",
        max_steps=100,
    )
    state = await agent.ainvoke("x")
    assert state["no_progress"] >= 1
    assert state["steps"] <= 4  # default no_progress_limit=3 caps it quickly


@pytest.mark.asyncio
async def test_plain_answer_ends_without_tools(fm):
    agent = Agent("chat", model=fm(AIMessage(content="hello there")))
    state = await agent.ainvoke("hi")
    assert state["steps"] == 1
    from remadk.agent.result import result_text

    assert result_text(state) == "hello there"
