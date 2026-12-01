"""Against a real Kafka-compatible broker (Redpanda): publish, consume in a group, commit, restart, redeliver.
Skipped when no broker is reachable."""

from __future__ import annotations

import uuid

from app.consumers.base import EventProcessor, KafkaEventConsumer
from app.events.schemas import make_event
from app.producers.producer import EventProducer, ensure_topics
from tests.conftest import eventually


async def test_publish_consume_restart_and_duplicate(db, kafka, publisher):
    await ensure_topics(kafka)
    producer = EventProducer(kafka, client_id="test")
    await producer.start()
    seen: list[str] = []
    tag = uuid.uuid4().hex[:8]

    async def handler(e):
        if e.payload.get("requested_by") == tag:
            seen.append(e.event_id)

    processor = EventProcessor(f"kafka-test-{tag}", handler, db, publisher)
    consumer = KafkaEventConsumer(processor, ["simulation-control"], f"kafka-test-{tag}", kafka, offset_reset="latest")
    await consumer.start()
    try:
        await eventually(lambda: _assigned(consumer), timeout=20)
        first = make_event("ScenarioRequested", {"scenario": "normal", "requested_by": tag}, source="test")
        await producer.publish(first, key="ALL")
        await eventually(lambda: _done(seen, 1), timeout=20)

        # consumer restart: rejoins the group and resumes after the committed offset (no reprocessing)
        await consumer.restart()
        await eventually(lambda: _assigned(consumer), timeout=20)
        second = make_event("ScenarioRequested", {"scenario": "normal", "requested_by": tag}, source="test")
        await producer.publish(second, key="ALL")
        await eventually(lambda: _done(seen, 2), timeout=20)
        assert seen == [first.event_id, second.event_id]

        # the same event delivered again by the broker: processed once
        await producer.publish(first, key="ALL")
        await eventually(lambda: _dup(processor), timeout=20)
        assert seen == [first.event_id, second.event_id]
    finally:
        await consumer.stop()
        await producer.stop()


async def _assigned(consumer):
    return consumer._consumer is not None and bool(consumer._consumer.assignment())


async def _done(seen, n):
    return len(seen) >= n


async def _dup(processor):
    return processor.stats["duplicates"] >= 1
