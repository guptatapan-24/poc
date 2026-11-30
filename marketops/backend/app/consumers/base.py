"""At-least-once consumption made safe: idempotency, bounded retries, a dead-letter queue, manual offset commits.

Responsibilities (deliberately separate):
- Redpanda/Kafka persists events and redelivers anything whose offset was not committed.
- `EventProcessor` (here, application code) decides whether an event was already handled (PostgreSQL table
  `event_processing`, unique per consumer + event_id), retries a failing handler with back-off, and after
  `max_attempts` moves the event to the `dead-letter` topic and the `dead_letters` table.
- Handlers keep business writes idempotent with natural keys (unique constraints), because a crash between the
  side effect and the "processed" mark means the event is delivered again.
- The ADK governs only what happens inside an agent run; it knows nothing about Kafka offsets.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from aiokafka import AIOKafkaConsumer, TopicPartition
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import correlation_id_var, event_id_var, log_fields
from app.events.schemas import DeadLetterPayload, EventEnvelope, make_event
from app.models import DeadLetter, EventProcessing, FaultInjection
from app.producers.producer import Publisher

log = logging.getLogger("marketops.consumer")

Handler = Callable[[EventEnvelope], Awaitable[None]]


class NonRetryableError(Exception):
    """The event can never succeed (bad data, broken contract): dead-letter it without retrying."""


class InjectedFault(Exception):
    """Raised by the fault-injection switch (reliability demo)."""


class EventProcessor:
    def __init__(self, consumer: str, handler: Handler, sessions: async_sessionmaker[AsyncSession], publisher: Publisher,
                 *, max_attempts: int = 3, backoff_seconds: float = 0.5, record_types: set[str] | None = None) -> None:
        self.consumer = consumer
        self.handler = handler
        self.sessions = sessions
        self.publisher = publisher
        self.max_attempts = max_attempts
        self.backoff = backoff_seconds
        self.stats = {"processed": 0, "duplicates": 0, "retries": 0, "dead_lettered": 0}

    async def process(self, raw: bytes, topic: str, partition: int | None = None, offset: int | None = None) -> str:
        """Returns processed, duplicate or dead_lettered. Never raises for a bad event: the offset can always move on."""
        started = time.monotonic()
        try:
            event = EventEnvelope.model_validate_json(raw)
        except ValidationError as e:
            fake_id = f"raw-{topic}-{partition}-{offset}"
            await self._dead_letter(fake_id, topic, "unparseable", _raw_json(raw), f"invalid envelope: {e.errors()[:3]}", 1)
            return "dead_lettered"

        correlation_id_var.set(event.correlation_id)
        event_id_var.set(event.event_id)
        async with self.sessions() as s, s.begin():
            await s.execute(insert(EventProcessing).values(
                consumer=self.consumer, event_id=event.event_id, event_type=event.event_type, topic=topic,
                correlation_id=event.correlation_id, status="PROCESSING", attempts=0).on_conflict_do_nothing(
                constraint="uq_processing_consumer_event"))
            row = (await s.execute(select(EventProcessing).where(
                EventProcessing.consumer == self.consumer, EventProcessing.event_id == event.event_id).with_for_update())).scalar_one()
            if row.status in ("PROCESSED", "DEAD_LETTERED"):
                row.duplicates += 1
                self.stats["duplicates"] += 1
                log_fields(log, logging.INFO, "duplicate event skipped", consumer=self.consumer, event_type=event.event_type,
                           previous_status=row.status)
                return "duplicate"
            attempts = row.attempts  # survives a restart in the middle of retrying

        while True:
            attempts += 1
            try:
                await self._set(event.event_id, attempts=attempts, status="PROCESSING")
                await self._maybe_inject_fault(event)
                try:
                    event.typed()
                except ValidationError as e:
                    raise NonRetryableError(f"payload does not match {event.event_type}: {e.errors()[:3]}") from e
                await self.handler(event)
            except Exception as e:  # noqa: BLE001 - every failure is recorded, then retried or dead-lettered
                error = f"{type(e).__name__}: {e}"[:2000]
                final = isinstance(e, NonRetryableError) or attempts >= self.max_attempts
                log_fields(log, logging.WARNING if not final else logging.ERROR, "handler failed",
                           consumer=self.consumer, event_type=event.event_type, attempt=attempts, final=final, error=error)
                await self._set(event.event_id, last_error=error, status="FAILED")
                if final:
                    await self._dead_letter(event.event_id, topic, event.event_type, event.model_dump(mode="json"), error,
                                            attempts)
                    await self._set(event.event_id, status="DEAD_LETTERED", processed_at=datetime.now(UTC))
                    return "dead_lettered"
                self.stats["retries"] += 1
                await asyncio.sleep(self.backoff * (2 ** (attempts - 1)))
                continue
            await self._set(event.event_id, status="PROCESSED", processed_at=datetime.now(UTC),
                            latency_ms=int((time.monotonic() - started) * 1000))
            self.stats["processed"] += 1
            return "processed"

    async def _set(self, event_id: str, **values: Any) -> None:
        async with self.sessions() as s, s.begin():
            await s.execute(update(EventProcessing).where(EventProcessing.consumer == self.consumer,
                                                          EventProcessing.event_id == event_id).values(**values))

    async def _maybe_inject_fault(self, event: EventEnvelope) -> None:
        async with self.sessions() as s, s.begin():
            fault = (await s.execute(select(FaultInjection).where(
                FaultInjection.consumer == self.consumer, FaultInjection.remaining > 0,
                (FaultInjection.event_type.is_(None)) | (FaultInjection.event_type == event.event_type))
                .order_by(FaultInjection.id).limit(1).with_for_update(skip_locked=True))).scalar_one_or_none()
            if fault is None:
                return
            fault.remaining -= 1
            note = fault.note
        raise InjectedFault(f"injected failure ({note or 'reliability demo'})")

    async def _dead_letter(self, event_id: str, topic: str, event_type: str, original: dict[str, Any], error: str,
                           attempts: int) -> None:
        async with self.sessions() as s, s.begin():
            await s.execute(insert(DeadLetter).values(event_id=event_id, consumer=self.consumer, topic=topic,
                                                      event_type=event_type, raw=original, error=error, attempts=attempts)
                            .on_conflict_do_nothing(constraint="uq_dead_letter_consumer_event"))
        self.stats["dead_lettered"] += 1
        corr = original.get("correlation_id") if isinstance(original, dict) else None
        dlq = make_event("DeadLetter", DeadLetterPayload(original_topic=topic, consumer=self.consumer, error=error,
                                                         attempts=attempts, original=original),
                         source=self.consumer, correlation_id=corr or f"dlq-{event_id}")
        try:
            await self.publisher.publish(dlq, key=event_id)
        except Exception:  # noqa: BLE001 - the table row is the durable record; the topic copy is best effort
            log.exception("could not publish to the dead-letter topic")


def _raw_json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {"value": value}
    except (ValueError, UnicodeDecodeError):
        return {"raw": raw[:4000].decode("utf-8", "replace")}


class KafkaEventConsumer:
    """One consumer-group member. Offsets are committed only after `EventProcessor.process` returns, so a crash
    re-delivers the event and the processor's idempotency check absorbs the duplicate."""

    def __init__(self, processor: EventProcessor, topics: list[str], group_id: str, bootstrap: str,
                 *, offset_reset: str = "earliest") -> None:
        self.processor, self.topics, self.group_id, self.bootstrap = processor, topics, group_id, bootstrap
        self.offset_reset = offset_reset
        self._consumer: AIOKafkaConsumer | None = None
        self._task: asyncio.Task[None] | None = None
        self.restarts = 0

    async def _open(self) -> None:
        for attempt in range(1, 31):
            try:
                self._consumer = AIOKafkaConsumer(*self.topics, bootstrap_servers=self.bootstrap, group_id=self.group_id,
                                                  enable_auto_commit=False, auto_offset_reset=self.offset_reset,
                                                  client_id=f"{self.group_id}-{self.processor.consumer}")
                await self._consumer.start()
                log_fields(log, logging.INFO, "consumer started", group=self.group_id, topics=self.topics)
                return
            except Exception as e:  # noqa: BLE001
                log_fields(log, logging.WARNING, "consumer start failed, retrying", attempt=attempt, error=str(e))
                await asyncio.sleep(min(2 * attempt, 10))
        raise RuntimeError("cannot start consumer")

    async def start(self) -> None:
        await self._open()
        self._task = asyncio.create_task(self._loop(), name=f"consume-{self.group_id}")

    async def _loop(self) -> None:
        assert self._consumer is not None
        consumer = self._consumer
        try:
            async for msg in consumer:
                await self.processor.process(msg.value, msg.topic, msg.partition, msg.offset)
                await consumer.commit({TopicPartition(msg.topic, msg.partition): msg.offset + 1})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("consumer loop crashed; restarting")
            asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(self.restart()))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        if self._consumer is not None:
            await self._consumer.stop()
            self._consumer = None

    async def restart(self) -> None:
        """Leave the group and join again: processing resumes from the last committed offset."""
        log_fields(log, logging.INFO, "consumer restarting", group=self.group_id)
        await self.stop()
        self.restarts += 1
        await self.start()
