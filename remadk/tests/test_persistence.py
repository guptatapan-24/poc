import pytest
from langchain_core.messages import AIMessage

from remadk import Agent, Master, make_checkpointer, run_master_result


def _finish(fm, tc, summary="ok"):
    return fm(tc("finish", {"summary": summary}, "z"))


def _human_texts(state):
    return [
        m.content
        for m in state.get("messages", [])
        if m.__class__.__name__ == "HumanMessage" and isinstance(m.content, str)
    ]


@pytest.mark.asyncio
async def test_memory_checkpointer_resumes_by_thread(fm, tc):
    cp = make_checkpointer("memory")
    a1 = Agent("a", model=_finish(fm, tc), mode="single_shot", checkpointer=cp)
    await a1.ainvoke("first", thread_id="t1")

    # Fresh agent (simulated restart) sharing the same checkpointer + thread.
    a2 = Agent("a", model=_finish(fm, tc), mode="single_shot", checkpointer=cp)
    g = a2.build_graph(checkpointer=cp)
    snap = g.get_state({"configurable": {"thread_id": "t1"}})
    assert "first" in [m.content for m in snap.values["messages"] if isinstance(m.content, str)]

    # Continue the SAME thread -> history accumulates across invocations.
    state2 = await a2.ainvoke("second", thread_id="t1")
    assert "first" in _human_texts(state2) and "second" in _human_texts(state2)


def test_sqlite_checkpointer_survives_new_saver(tmp_path, fm, tc):
    # SqliteSaver is sync-only -> use the sync invoke path (async needs aiosqlite).
    path = str(tmp_path / "cp.sqlite")
    cp1 = make_checkpointer("sqlite", path=path)
    a = Agent("a", model=_finish(fm, tc), mode="single_shot", checkpointer=cp1)
    a.invoke("hello sqlite", thread_id="t1")

    # Brand-new saver over the same file = process restart. State must persist.
    cp2 = make_checkpointer("sqlite", path=path)
    g = Agent("a", model=_finish(fm, tc)).build_graph(checkpointer=cp2)
    snap = g.get_state({"configurable": {"thread_id": "t1"}})
    assert snap.values
    assert "hello sqlite" in [
        m.content for m in snap.values["messages"] if isinstance(m.content, str)
    ]


@pytest.mark.asyncio
async def test_child_subagent_thread_checkpointed(fm, tc):
    cp = make_checkpointer("memory")
    worker = Agent("worker", model=_finish(fm, tc, "worker-done"), mode="single_shot")
    master = Master(
        "orch",
        sub_agents=[worker],
        max_steps=6,
        checkpointer=cp,
        model=fm(
            tc("delegate_to_worker", {"task": "do"}, "d"),
            tc("finish", {"summary": "all done"}, "f"),
        ),
    )
    await run_master_result(master, "go", thread_id="sess-1")

    # The child ran under thread '<parent>/worker' on the SAME saver.
    g = worker.build_graph(checkpointer=cp)
    snap = g.get_state({"configurable": {"thread_id": "sess-1/worker"}})
    assert snap.values and snap.values.get("messages")
