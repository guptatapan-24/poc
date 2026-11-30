"""The event recorder: its own consumer group on every topic. Writes each event to the `events` table (idempotent on
event_id) for the Event Explorer and pushes it to WebSocket clients. It is an observer: no business logic."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiokafka import AIOKafkaConsumer
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.ws import Hub
from app.events.schemas import EventEnvelope
from app.events.topics import ALL_TOPICS
from app.models import EventRecord

log = logging.getLogger("marketops.recorder")


def summarize(event: EventEnvelope) -> dict[str, Any]:
    return {"event_id": event.event_id, "event_type": event.event_type, "topic": event.topic, "source": event.source,
            "correlation_id": event.correlation_id, "timestamp": event.timestamp.isoformat(), "payload": event.payload}


class EventRecorder:
    def __init__(self, bootstrap: str, sessions: async_sessionmaker[AsyncSession], hub: Hub) -> None:
        self.bootstrap, self.sessions, self.hub = bootstrap, sessions, hub
        self._task: asyncio.Task[None] | None = None
        self.consumer: AIOKafkaConsumer | None = None

    async def start(self) -> None:
        self.consumer = AIOKafkaConsumer(*ALL_TOPICS, bootstrap_servers=self.bootstrap, group_id="marketops-event-recorder",
                                         enable_auto_commit=False, auto_offset_reset="earliest")
        await self.consumer.start()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        if self.consumer:
            await self.consumer.stop()

    async def _loop(self) -> None:
        assert self.consumer is not None
        while True:
            try:
                batches = await self.consumer.getmany(timeout_ms=500, max_records=500)
                rows, live = [], []
                for tp, messages in batches.items():
                    for m in messages:
                        try:
                            e = EventEnvelope.model_validate_json(m.value)
                        except ValidationError:
                            continue  # malformed: the consuming services dead-letter it; nothing to record
                        rows.append(dict(event_id=e.event_id, event_type=e.event_type, topic=m.topic, source=e.source,
                                         correlation_id=e.correlation_id, causation_id=e.causation_id, ts=e.timestamp,
                                         payload=e.payload, partition=m.partition, offset=m.offset))
                        live.append(summarize(e))
                if rows:
                    async with self.sessions() as s, s.begin():
                        await s.execute(insert(EventRecord).values(rows).on_conflict_do_nothing(index_elements=["event_id"]))
                if batches:
                    await self.consumer.commit()
                for item in live:
                    await self.hub.broadcast({"type": "event", "event": item})
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("recorder batch failed")
                await asyncio.sleep(1)
