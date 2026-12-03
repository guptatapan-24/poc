"""Action Service process: consumes ActionApproved from action-events and executes it after validating the approval.

Deterministic code, not an LLM agent. It is the only holder of `action:execute` in MarketOps.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.approvals.service import ApprovalError
from app.consumers.base import EventProcessor, KafkaEventConsumer
from app.core.config import Settings
from app.events import topics
from app.events.schemas import EventEnvelope
from app.models import AgentRecord
from app.producers.producer import Publisher
from app.services.actions import execute_action

log = logging.getLogger("marketops.action_service")
SERVICE_ID = "action_service"


class ActionService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], publisher: Publisher) -> None:
        self.sessions, self.publisher = sessions, publisher

    async def handle(self, event: EventEnvelope) -> None:
        if event.event_type == "ActionApproved":
            action_id = event.payload["action_id"]
        elif event.event_type == "ComplianceCleared" and event.payload.get("action_id"):
            action_id = event.payload["action_id"]  # an activation a person requested, now cleared by compliance
        else:
            return
        try:
            await execute_action(self.sessions, self.publisher, action_id, executor=SERVICE_ID)
        except ApprovalError as e:  # recorded as BLOCKED + audited; retrying would not change the answer
            log.warning("action %s blocked: %s", action_id, e.message)

    async def heartbeat(self, status: str = "IDLE") -> None:
        values = dict(name="Action Service", description="Executes approved simulated actions after validating the "
                      "human approval. Deterministic service, not an LLM agent; sole holder of action:execute.",
                      config_path="", permissions=["action:execute", "approval:read"], denied=[], approvals=[],
                      limits={}, tools=[], model="deterministic service (no LLM)", llm_mode="n/a", status=status,
                      authority="L3 executes approved actions only",
                      last_heartbeat=datetime.now(UTC))
        async with self.sessions() as s, s.begin():
            await s.execute(insert(AgentRecord).values(id=SERVICE_ID, **values)
                            .on_conflict_do_update(index_elements=["id"], set_=values))


async def run_action_service(settings: Settings, sessions: async_sessionmaker[AsyncSession], publisher: Publisher) -> None:
    svc = ActionService(sessions, publisher)
    processor = EventProcessor(SERVICE_ID, svc.handle, sessions, publisher, max_attempts=settings.consumer_max_attempts,
                               backoff_seconds=settings.consumer_backoff_seconds)
    consumer = KafkaEventConsumer(processor, [topics.ACTION_EVENTS, topics.COMPLIANCE_EVENTS], "marketops-action-service",
                                  settings.kafka_bootstrap)
    await consumer.start()
    try:
        while True:
            await svc.heartbeat()
            await asyncio.sleep(10)
    finally:
        await consumer.stop()
        await svc.heartbeat("STOPPED")
