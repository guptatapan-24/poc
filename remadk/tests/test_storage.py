import importlib.util

import pytest
from langchain_core.messages import AIMessage

from remadk import (
    Agent,
    CompositeStorage,
    LocalStorage,
    Master,
    make_storage,
    run_master_result,
)
from remadk.memory.base import Episode
from remadk.storage.local import FileKV


def _finish(fm, tc, summary="ok"):
    return fm(tc("finish", {"summary": summary}, "z"))


# --- the storage suite: identical assertions, any provider --------------------
def _exercise_storage_suite(provider):
    """KV + episodic + activity + event_sink + skills — backend-agnostic."""
    # KV
    kv = provider.kv()
    kv.set("name", "rem")
    assert kv.get("name") == "rem"
    assert kv.items()["name"] == "rem"

    # episodic
    epi = provider.episodic(max_size=10)
    epi.add(Episode(goal="deploy fastapi to vps", outcome="ok", success=True))
    epi.add(Episode(goal="bake a cake", outcome="done", success=True))
    hits = epi.search("deploy api server", k=1)
    assert hits and "deploy" in hits[0][0].goal

    # activity
    log = provider.activity_log()
    log.start(run_id="r1", agent="a", thread_id="t1", goal="g")
    log.finish("r1", status="completed", steps=2, outcome="done")
    assert log.get("r1").status == "completed"

    # events
    sink = provider.event_sink()
    assert callable(sink.put)
    # skills
    skills = provider.skills()
    assert hasattr(skills, "register")


def test_local_storage_suite(tmp_path):
    _exercise_storage_suite(LocalStorage(tmp_path / "ls"))


def test_composite_over_local_identical(tmp_path):
    # CompositeStorage with no overrides == local behaviour, zero code change.
    _exercise_storage_suite(CompositeStorage(base=LocalStorage(tmp_path / "cs")))


def test_filekv_durable_across_instances(tmp_path):
    p = tmp_path / "kv.json"
    FileKV(p).set("k", {"a": 1})
    assert FileKV(p).get("k") == {"a": 1}  # reload from disk


def test_dir_skill_registry_persists(tmp_path):
    ls = LocalStorage(tmp_path / "proj")
    reg = ls.skills()
    from remadk import Skill

    reg.register(Skill(name="deploy-x", description="ship x", body="1. do it"))
    # A fresh provider over the same dir reloads the skill from markdown.
    assert LocalStorage(tmp_path / "proj").skills().get("deploy-x") is not None


def test_composite_mixes_one_axis(tmp_path):
    # Override only episodic; everything else stays local — proves mixability.
    sentinel = LocalStorage(tmp_path / "b").episodic(max_size=3)
    sentinel.add(Episode(goal="seeded", outcome="x"))
    comp = CompositeStorage(
        base=LocalStorage(tmp_path / "b"),
        episodic_factory=lambda **kw: sentinel,
    )
    assert comp.episodic().all()[0].goal == "seeded"   # overridden axis
    comp.kv().set("z", 1)
    assert comp.kv().get("z") == 1                       # base axis still works


def test_make_storage_unknown_rejected():
    with pytest.raises(ValueError):
        make_storage("nope")


def test_make_storage_memory_async_safe():
    prov = make_storage("memory")
    cp = prov.checkpointer()
    assert cp.__class__.__name__ == "InMemorySaver"


# --- wiring into agents -------------------------------------------------------
@pytest.mark.asyncio
async def test_master_uses_storage_checkpointer(tmp_path, fm, tc):
    storage = make_storage("local", path=str(tmp_path / "m"))  # memory checkpoint (async-safe)
    master = Master("orch", max_steps=4, model=_finish(fm, tc), storage=storage)
    assert master.checkpointer is not None
    res = await run_master_result(master, "go", thread_id="s1")
    assert res["text"]


def test_storage_sqlite_durable_resume(tmp_path, fm, tc):
    # local with explicit sqlite checkpoint -> durable across a "restart" (sync path)
    storage = LocalStorage(tmp_path / "dur", checkpoint="sqlite")
    cp = storage.checkpointer()
    a = Agent("a", model=_finish(fm, tc), mode="single_shot", checkpointer=cp)
    a.invoke("persist me", thread_id="t1")

    cp2 = LocalStorage(
        tmp_path / "dur", checkpoint="sqlite", checkpoint_path=storage._checkpoint_path
    ).checkpointer()
    g = Agent("a", model=_finish(fm, tc)).build_graph(checkpointer=cp2)
    snap = g.get_state({"configurable": {"thread_id": "t1"}})
    assert snap.values and "persist me" in [
        m.content for m in snap.values["messages"] if isinstance(m.content, str)
    ]


# --- opt-in backends fail cleanly when the extra is absent --------------------
@pytest.mark.skipif(
    importlib.util.find_spec("psycopg") is not None, reason="postgres extra installed"
)
def test_postgres_storage_clean_error_without_extra():
    storage = make_storage("postgres", conn_string="postgresql://x")
    with pytest.raises(ImportError, match="remadk\\[postgres\\]"):
        storage.checkpointer()


@pytest.mark.skipif(
    importlib.util.find_spec("qdrant_client") is not None, reason="vector extra installed"
)
def test_vector_storage_clean_error_without_extra():
    storage = make_storage("vector", backend="qdrant")
    with pytest.raises(ImportError, match="remadk\\[vector\\]"):
        storage.episodic()


@pytest.mark.skipif(importlib.util.find_spec("redis") is not None, reason="redis extra installed")
def test_redis_storage_clean_error_without_extra():
    storage = make_storage("redis")
    with pytest.raises(ImportError, match="remadk\\[redis\\]"):
        storage.kv()
