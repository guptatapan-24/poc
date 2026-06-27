import pytest

from remadk import ActivityLog, EventStream, Master, run_master
from remadk.metrics import get_metrics
from remadk.observability import Tracer, bootstrap_observability
from remadk.streaming import Event, InMemorySink


def test_seq_increments_and_replay():
    s = EventStream()
    s.bind(run_id="r1", thread_id="t1")
    a = s.emit({"type": "a", "x": 1})
    b = s.emit({"type": "b"})
    assert (a.seq, b.seq) == (1, 2)
    assert a.run_id == "r1" and a.payload == {"x": 1}
    assert [e.seq for e in s.replay(0)] == [1, 2]
    assert [e.seq for e in s.replay(1)] == [2]   # catch-up after reconnect at seq 1


def test_transient_not_buffered_but_sinked():
    sink = InMemorySink()
    s = EventStream(sink=sink)
    s.emit({"type": "durable"})
    s.emit({"type": "heartbeat", "durable": False})
    assert len(s.replay(0)) == 1            # only durable retained for replay
    assert len(sink.events) == 2            # sink sees both


@pytest.mark.asyncio
async def test_run_emits_granular_events(fm, tc):
    from remadk import Agent

    sub = Agent("worker", model=fm(tc("finish", {"summary": "w"}, "w")), mode="single_shot")
    master = Master(
        "orch",
        sub_agents=[sub],
        max_steps=8,
        model=fm(
            tc("delegate_to_worker", {"task": "do"}, "d"),
            tc("finish", {"summary": "done"}, "f"),
        ),
    )
    stream = EventStream()
    events, result = [], None
    async for ev in run_master(master, "go", thread_id="s1", stream=stream):
        if ev["type"] == "event":
            events.append(ev["event"]["type"])
        elif ev["type"] == "result":
            result = ev
    assert "llm_turn" in events
    assert "tool_result" in events
    assert "delegation" in events
    # seq monotonic + replayable from the shared stream
    assert [e.seq for e in stream.replay(0)] == sorted(e.seq for e in stream.replay(0))
    assert result["last_seq"] == stream.last_seq()


@pytest.mark.asyncio
async def test_activity_log_records_run(fm, tc):
    log = ActivityLog()
    master = Master("orch", max_steps=4, model=fm(tc("finish", {"summary": "ok"}, "f")))
    async for _ in run_master(master, "hello", thread_id="s9", activity=log):
        pass
    recs = log.by_thread("s9")
    assert len(recs) == 1
    rec = recs[0]
    assert rec.status == "completed" and rec.agent == "orch"
    assert rec.goal == "hello" and rec.ended_at is not None


@pytest.mark.asyncio
async def test_usage_metrics_mixed_workload(fm, tc):
    from remadk import Agent

    get_metrics().reset()
    sub = Agent("worker", model=fm(tc("finish", {"summary": "w"}, "w")), mode="single_shot")
    master = Master(
        "orch",
        sub_agents=[sub],
        max_steps=8,
        model=fm(
            tc("delegate_to_worker", {"task": "do"}, "d"),
            tc("finish", {"summary": "done"}, "f"),
        ),
    )
    async for _ in run_master(master, "go", thread_id="s1"):
        pass
    snap = get_metrics().snapshot()
    assert "orch" in snap["llm"] and "worker" in snap["llm"]   # per-sub-agent LLM usage
    assert "delegate_to_worker" in snap["tool"]
    hc = get_metrics().hot_cold(top=3)
    assert hc["hot"]  # hot list populated


def test_bootstrap_observability_fail_open_bad_endpoint():
    # A bad/unreachable OTLP endpoint must not raise — fail-open.
    class Cfg:
        enabled = True
        service_name = "remadk-test"
        otlp_endpoint = "http://127.0.0.1:1/v1/traces"  # unreachable

    tracer = bootstrap_observability(Cfg())
    assert isinstance(tracer, Tracer)
    with tracer.span("x") as sp:  # still usable
        sp.set(ok=1)
