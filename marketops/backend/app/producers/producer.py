"""Event producer. acks=all + idempotent producer, a partition key per aggregate (symbol, strategy, incident) so the
events of one aggregate stay ordered, and retries with back-off around transient broker errors."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from aiokafka import AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import KafkaError, TopicAlreadyExistsError

from app.core.logging import log_fields
from app.events.schemas import EventEnvelope
from app.events.topics import ALL_TOPICS

log = logging.getLogger("marketops.producer")


class Publisher(Protocol):
    async def publish(self, event: EventEnvelope, key: str | None = None) -> None: ...


class EventProducer:
    def __init__(self, bootstrap: str, client_id: str, *, retries: int = 5) -> None:
        self.bootstrap, self.client_id, self.retries = bootstrap, client_id, retries
        self._producer: AIOKafkaProducer | None = None

    async def start(self) -> None:
        for attempt in range(1, 31):
            try:
                self._producer = AIOKafkaProducer(bootstrap_servers=self.bootstrap, client_id=self.client_id,
                                                  acks="all", enable_idempotence=True, linger_ms=5)
                await self._producer.start()
                return
            except KafkaError as e:
                log_fields(log, logging.WARNING, "broker not ready, retrying", attempt=attempt, error=str(e))
                await asyncio.sleep(min(2 * attempt, 10))
        raise RuntimeError(f"cannot reach Kafka at {self.bootstrap}")

    async def stop(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None

    async def publish(self, event: EventEnvelope, key: str | None = None) -> None:
        assert self._producer is not None, "producer not started"
        value = event.model_dump_json().encode()
        headers = [("event_type", event.event_type.encode()), ("correlation_id", event.correlation_id.encode())]
        delay = 0.2
        for attempt in range(1, self.retries + 1):
            try:
                await self._producer.send_and_wait(event.topic, value=value, key=key.encode() if key else None,
                                                   headers=headers)
                log_fields(log, logging.DEBUG, "published", topic=event.topic, event_type=event.event_type,
                           event_id=event.event_id, correlation_id=event.correlation_id)
                return
            except KafkaError as e:
                if attempt == self.retries:
                    raise
                log_fields(log, logging.WARNING, "publish failed, retrying", attempt=attempt, error=str(e))
                await asyncio.sleep(delay)
                delay *= 2

    async def publish_raw(self, topic: str, value: bytes, key: str | None = None) -> None:
        """Only for the reliability demo: put a malformed message on a topic."""
        assert self._producer is not None
        await self._producer.send_and_wait(topic, value=value, key=key.encode() if key else None)


class MemoryPublisher:
    """Collects events instead of sending them: for unit tests."""

    def __init__(self) -> None:
        self.events: list[tuple[EventEnvelope, str | None]] = []

    async def publish(self, event: EventEnvelope, key: str | None = None) -> None:
        self.events.append((event, key))

    def of_type(self, event_type: str) -> list[EventEnvelope]:
        return [e for e, _ in self.events if e.event_type == event_type]


async def ensure_topics(bootstrap: str, partitions: int = 3) -> list[str]:
    """Create missing topics. Safe to call from every service at start-up."""
    for attempt in range(1, 31):
        admin = AIOKafkaAdminClient(bootstrap_servers=bootstrap, client_id="marketops-admin")
        try:
            await admin.start()
            existing = set(await admin.list_topics())
            missing = [t for t in ALL_TOPICS if t not in existing]
            if missing:
                try:
                    await admin.create_topics([NewTopic(t, num_partitions=partitions, replication_factor=1) for t in missing])
                except TopicAlreadyExistsError:
                    pass
            return missing
        except KafkaError as e:
            log_fields(log, logging.WARNING, "topic init: broker not ready", attempt=attempt, error=str(e))
            await asyncio.sleep(min(2 * attempt, 10))
        finally:
            await admin.close()
    raise RuntimeError(f"cannot reach Kafka at {bootstrap}")
