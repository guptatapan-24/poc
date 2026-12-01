"""At-least-once delivery made safe: duplicates, retries, dead letters, bad messages (PostgreSQL-backed)."""

from __future__ import annotations

from sqlalchemy import func, select

from app.consumers.base import EventProcessor
from app.events.schemas import make_event
from app.models import DeadLetter, EventProcessing, FaultInjection


def risk_event():
    return make_event("ScenarioRequested", {"scenario": "crash", "symbol": "RELIANCE"}, source="test", correlation_id="c-1")


async def proc_row(sessions, consumer, event_id):
    async with sessions() as s:
        return (await s.execute(select(EventProcessing).where(EventProcessing.consumer == consumer,
                                                              EventProcessing.event_id == event_id))).scalar_one()


async def test_duplicate_event_is_processed_once(db, publisher):
    calls = []

    async def handler(e):
        calls.append(e.event_id)

    p = EventProcessor("c1", handler, db, publisher)
    e = risk_event()
    raw = e.model_dump_json().encode()
    assert await p.process(raw, "simulation-control") == "processed"
    assert await p.process(raw, "simulation-control") == "duplicate"
    assert await p.process(raw, "simulation-control") == "duplicate"
    assert calls == [e.event_id]
    row = await proc_row(db, "c1", e.event_id)
    assert row.status == "PROCESSED" and row.duplicates == 2


async def test_each_consumer_group_processes_independently(db, publisher):
    seen = []

    async def handler(e):
        seen.append(e.event_id)

    raw = risk_event().model_dump_json().encode()
    assert await EventProcessor("a", handler, db, publisher).process(raw, "t") == "processed"
    assert await EventProcessor("b", handler, db, publisher).process(raw, "t") == "processed"
    assert len(seen) == 2


async def test_transient_failure_is_retried_then_succeeds(db, publisher):
    attempts = []

    async def flaky(e):
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionError("temporary")

    p = EventProcessor("c2", flaky, db, publisher, max_attempts=3, backoff_seconds=0.01)
    e = risk_event()
    assert await p.process(e.model_dump_json().encode(), "t") == "processed"
    row = await proc_row(db, "c2", e.event_id)
    assert row.status == "PROCESSED" and row.attempts == 3 and "temporary" in row.last_error
    assert p.stats["retries"] == 2


async def test_repeated_failure_goes_to_the_dead_letter_queue(db, publisher):
    async def broken(e):
        raise RuntimeError("cannot process")

    p = EventProcessor("c3", broken, db, publisher, max_attempts=3, backoff_seconds=0.01)
    e = risk_event()
    assert await p.process(e.model_dump_json().encode(), "simulation-control") == "dead_lettered"
    row = await proc_row(db, "c3", e.event_id)
    assert row.status == "DEAD_LETTERED" and row.attempts == 3
    async with db() as s:
        dl = (await s.execute(select(DeadLetter).where(DeadLetter.event_id == e.event_id))).scalar_one()
    assert dl.consumer == "c3" and dl.attempts == 3 and "cannot process" in dl.error and dl.raw["event_id"] == e.event_id
    dlq = publisher.of_type("DeadLetter")
    assert len(dlq) == 1 and dlq[0].payload["original"]["event_id"] == e.event_id
    assert dlq[0].correlation_id == "c-1"
    # a redelivery after dead-lettering changes nothing
    assert await p.process(e.model_dump_json().encode(), "simulation-control") == "duplicate"


async def test_malformed_message_is_dead_lettered_without_retrying(db, publisher):
    calls = []

    async def handler(e):
        calls.append(e)

    p = EventProcessor("c4", handler, db, publisher)
    assert await p.process(b"{not json", "risk-alerts", 0, 42) == "dead_lettered"
    assert calls == []
    async with db() as s:
        dl = (await s.execute(select(DeadLetter))).scalar_one()
    assert dl.event_id == "raw-risk-alerts-0-42" and dl.attempts == 1


async def test_invalid_payload_is_not_retried(db, publisher):
    calls = []

    async def handler(e):
        calls.append(e)

    bad = make_event("ScenarioRequested", {"scenario": "crash"}, source="t").model_copy(
        update={"payload": {"scenario": "meteor_strike"}})
    p = EventProcessor("c5", handler, db, publisher, max_attempts=3)
    assert await p.process(bad.model_dump_json().encode(), "t") == "dead_lettered"
    assert calls == []
    assert (await proc_row(db, "c5", bad.event_id)).attempts == 1


async def test_fault_injection_switch(db, publisher):
    """The reliability-demo switch: one injected failure is retried away; three exhaust the attempts."""
    async def ok(e):
        pass

    async with db() as s, s.begin():
        s.add(FaultInjection(consumer="c6", remaining=1, note="test"))
    p = EventProcessor("c6", ok, db, publisher, max_attempts=3, backoff_seconds=0.01)
    assert await p.process(risk_event().model_dump_json().encode(), "t") == "processed"
    async with db() as s, s.begin():
        s.add(FaultInjection(consumer="c6", remaining=3, note="test"))
    assert await p.process(risk_event().model_dump_json().encode(), "t") == "dead_lettered"
    async with db() as s:
        left = (await s.execute(select(func.sum(FaultInjection.remaining)))).scalar_one()
    assert left == 0
