import pytest

from remadk import Agent, Chain, Master, WorkflowGraph, run_master_result


@pytest.mark.asyncio
async def test_chain_threads_output(fm, tc):
    step1 = Agent("step1", model=fm(tc("finish", {"summary": "S1"}, "a")), mode="single_shot")
    chain = Chain([step1, lambda s: s + "->S2"])
    out = await chain.run("start")
    assert out == "S1->S2"


@pytest.mark.asyncio
async def test_workflow_dag_diamond():
    wf = (
        WorkflowGraph()
        .add("a", lambda s: "A")
        .add("b", lambda s: s + "+B", deps=["a"])
        .add("c", lambda s: s + "+C", deps=["a"])
        .add("d", lambda s: s, deps=["b", "c"])
    )
    res = await wf.run("x")
    assert res["a"] == "A"
    assert "A+B" in res["b"] and "A+C" in res["c"]
    assert "A+B" in res["d"] and "A+C" in res["d"]  # d sees both parents


@pytest.mark.asyncio
async def test_workflow_detects_cycle():
    wf = WorkflowGraph().add("a", lambda s: s, deps=["b"]).add("b", lambda s: s, deps=["a"])
    with pytest.raises(ValueError):
        await wf.run("x")


@pytest.mark.asyncio
async def test_chain_mode_rejected_by_agent_loop(fm, tc):
    m = Master("m", mode="chain", model=fm(tc("finish", {"summary": "x"}, "f")))
    with pytest.raises(ValueError, match="chain"):
        await run_master_result(m, "go")
