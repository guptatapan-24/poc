from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import setup_logging
from app.database.seed import seed
from app.database.session import dispose_engine, session_factory
from app.producers.producer import EventProducer, ensure_topics

log = logging.getLogger("marketops.workers")
Service = Callable[[Settings, async_sessionmaker[AsyncSession], EventProducer], Awaitable[None]]


def _simulator() -> Service:
    from app.simulator.service import run_simulator
    return run_simulator


def _agent(module: str, cls: str) -> Callable[[], Service]:
    def load() -> Service:
        import importlib

        worker_cls = getattr(importlib.import_module(module), cls)

        async def run(settings: Settings, sessions: async_sessionmaker[AsyncSession], producer: EventProducer) -> None:
            await worker_cls(settings, sessions, producer).serve()
        return run
    return load


def _action_service() -> Service:
    from app.services.action_worker import run_action_service
    return run_action_service


SERVICES: dict[str, Callable[[], Service]] = {
    "simulator": _simulator,
    "market-agent": _agent("app.agents.market_agent.worker", "MarketAgentWorker"),
    "risk-agent": _agent("app.agents.risk_agent.worker", "RiskAgentWorker"),
    "execution-agent": _agent("app.agents.execution_agent.worker", "ExecutionAgentWorker"),
    "incident-coordinator": _agent("app.agents.incident_agent.worker", "IncidentCoordinatorWorker"),
    "compliance-agent": _agent("app.agents.compliance_agent.worker", "ComplianceAgentWorker"),
    "rebalancer-agent": _agent("app.agents.rebalancer_agent.worker", "RebalancerAgentWorker"),
    "action-service": _action_service,
}


async def main(name: str) -> None:
    settings = get_settings()
    setup_logging(name)
    await ensure_topics(settings.kafka_bootstrap, settings.topic_partitions)
    sessions = session_factory()
    await seed(sessions, settings.symbols)
    producer = EventProducer(settings.kafka_bootstrap, client_id=f"marketops-{name}")
    await producer.start()
    try:
        names = list(SERVICES) if name == "all" else [name]
        await asyncio.gather(*(SERVICES[n]()(settings, sessions, producer) for n in names))
    finally:
        await producer.stop()
        await dispose_engine()
