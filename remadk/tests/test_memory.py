import math

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from remadk import Agent
from remadk.memory import (
    EpisodicMemory,
    HashingEmbedder,
    InMemoryEpisodicStore,
    LearningLoop,
    LongTermMemory,
    ShortTermMemory,
)


def test_embedder_deterministic_and_normalised():
    e = HashingEmbedder()
    v1 = e.embed("deploy a fastapi backend")
    v2 = e.embed("deploy a fastapi backend")
    assert v1 == v2
    assert math.isclose(math.sqrt(sum(x * x for x in v1)), 1.0, rel_tol=1e-6)


def test_episodic_retrieval_ranks_similar_first():
    mem = EpisodicMemory()
    mem.record("build a react dashboard with charts", outcome="done")
    mem.record("cook pasta carbonara", outcome="done")
    hits = mem.retrieve("create a react dashboard ui", k=2)
    assert hits[0][0].goal.startswith("build a react dashboard")
    assert hits[0][1] > hits[1][1]


def test_episodic_pruning_caps_size():
    store = InMemoryEpisodicStore(max_size=3)
    mem = EpisodicMemory(store)
    for i in range(10):
        mem.record(f"task {i}")
    assert len(mem) == 3
    goals = {ep.goal for ep in store.all()}
    assert goals == {"task 7", "task 8", "task 9"}  # most recent kept


def test_long_term_kv_and_prompt_block():
    lt = LongTermMemory()
    assert lt.as_prompt_block() == ""
    lt.remember("preferred_db", "postgres")
    assert lt.recall("preferred_db") == "postgres"
    assert "preferred_db: postgres" in lt.as_prompt_block()


def test_short_term_trims_oldest_keeps_system():
    st = ShortTermMemory(max_tokens=10)  # ~40 chars budget
    msgs = [SystemMessage(content="keep me")] + [
        HumanMessage(content="x" * 60) for _ in range(5)
    ]
    out = st.manage(msgs)
    assert out[0].content == "keep me"  # system preserved
    assert len(out) < len(msgs)         # oldest turns dropped


def test_learning_guidance_marks_failures():
    loop = LearningLoop()
    loop.record("deploy node api to vps", outcome="used pm2", success=True)
    loop.record("deploy node api to vps", outcome="raw nohup crashed", success=False)
    g = loop.guidance("deploy a node api on a vps")
    assert "deploy node api" in g
    assert "failed" in g.lower()


@pytest.mark.asyncio
async def test_learning_loop_injects_guidance_and_records(fm, tc):
    """Write-after on run 1; retrieve-before injects guidance on run 2."""
    loop = LearningLoop()
    seen: list = []

    class Recorder:
        def bind_tools(self, *a, **k):
            return self

        def invoke(self, messages):
            seen.append(messages)
            return AIMessage(
                content="", tool_calls=[{"name": "finish", "args": {"summary": "shipped"}, "id": "z"}]
            )

    agent = Agent("builder", model=Recorder(), mode="single_shot", learning=loop)

    await agent.ainvoke("build a flask todo api")
    assert len(loop.memory) == 1  # episode written after the run

    seen.clear()
    await agent.ainvoke("build a flask notes api")
    blob = " ".join(
        m.content for m in seen[0] if isinstance(m, SystemMessage) and isinstance(m.content, str)
    )
    assert "LEARNED FROM PAST" in blob       # guidance injected on the 2nd run
    assert "flask todo api" in blob          # the prior episode surfaced
