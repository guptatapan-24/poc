import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from remadk import Agent, Master, run_batch, run_master_result
from remadk.tools import ToolContext, tool


def _capture_agent(name, fm, tc, sink):
    """A sub-agent whose model records the messages it actually received."""

    @tool
    def echo(ctx, text: str) -> str:
        """echo"""
        return text

    class Recorder:
        def bind_tools(self, *a, **k):
            return self

        def invoke(self, messages):
            sink.append(messages)
            from langchain_core.messages import AIMessage

            return AIMessage(content="", tool_calls=[{"name": "finish", "args": {"summary": "ok"}, "id": "z"}])

    return Agent(name, tools=[echo], model=Recorder(), mode="single_shot")


@pytest.mark.asyncio
async def test_master_delegates_and_folds_results(fm, tc):
    sub = Agent("worker", model=fm(tc("finish", {"summary": "worker-result"}, "w")), mode="single_shot")
    master = Master(
        "orch",
        sub_agents=[sub],
        max_steps=8,
        model=fm(
            tc("delegate_to_worker", {"task": "do it"}, "d"),
            tc("finish", {"summary": "all done"}, "f"),
        ),
    )
    res = await run_master_result(master, "go", thread_id="s1")
    assert res["text"] == "all done"
    assert res["delegations"]["worker"]["result"] == "worker-result"


@pytest.mark.asyncio
async def test_sub_agent_gets_scoped_context_no_history_bleed(fm, tc):
    sink: list = []
    sub = _capture_agent("worker", fm, tc, sink)
    master = Master(
        "orch",
        sub_agents=[sub],
        max_steps=8,
        model=fm(
            tc("delegate_to_worker", {"task": "JUST THE TASK"}, "d"),
            tc("finish", {"summary": "done"}, "f"),
        ),
    )
    await run_master_result(master, "SECRET MASTER HISTORY", thread_id="s1")
    received = sink[0]
    blob = " ".join(getattr(m, "content", "") for m in received if isinstance(m.content, str))
    assert "JUST THE TASK" in blob
    assert "SECRET MASTER HISTORY" not in blob  # master history never bleeds in


@pytest.mark.asyncio
async def test_single_root_invariant(fm, tc):
    agent = Agent("solo", model=fm(tc("finish", {"summary": "x"}, "f")), mode="single_shot")
    with pytest.raises(TypeError):
        await run_master_result(agent, "x")


@pytest.mark.asyncio
async def test_batch_runner(fm, tc):
    # Each input runs independently; a fresh fake model per call would be ideal,
    # but the fake repeats its last turn, so finish on turn 1 keeps each run bounded.
    def make_master():
        return Master("orch", max_steps=4, model=fm(tc("finish", {"summary": "done"}, "f")))

    master = make_master()
    results = await run_batch(master, ["a", "b", "c"], max_concurrency=2)
    assert len(results) == 3
    assert all(r["text"] == "done" for r in results)
