"""MarketOps API: REST + WebSocket. Paper trading / simulation only: no broker connection exists anywhere."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.recorder import EventRecorder
from app.api.routes import governance, operations, trading
from app.api.ws import Hub
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.database.seed import seed
from app.database.session import dispose_engine, session_factory
from app.producers.producer import EventProducer, ensure_topics

log = logging.getLogger("marketops.api")


async def retention(app: FastAPI) -> None:
    """Market ticks are high volume: keep two hours of them in the event log and processing table."""
    while True:
        await asyncio.sleep(300)
        cutoff = datetime.now(UTC) - timedelta(hours=2)
        try:
            async with app.state.sessions() as s, s.begin():
                await s.execute(text("delete from events where event_type='MarketTick' and ts < :c"), {"c": cutoff})
                await s.execute(text("delete from event_processing where event_type='MarketTick' and status='PROCESSED' "
                                     "and first_seen_at < :c"), {"c": cutoff})
                await s.execute(text("delete from market_data where ts < :c"), {"c": datetime.now(UTC) - timedelta(days=1)})
        except Exception:  # noqa: BLE001
            log.exception("retention failed")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging("api")
    app.state.settings = settings
    app.state.sessions = session_factory()
    app.state.hub = Hub()
    if not getattr(app.state, "skip_infra", False):
        await ensure_topics(settings.kafka_bootstrap, settings.topic_partitions)
        await seed(app.state.sessions, settings.symbols)
        app.state.producer = EventProducer(settings.kafka_bootstrap, client_id="marketops-api")
        await app.state.producer.start()
        app.state.recorder = EventRecorder(settings.kafka_bootstrap, app.state.sessions, app.state.hub)
        await app.state.recorder.start()
        task = asyncio.create_task(retention(app))
    try:
        yield
    finally:
        if not getattr(app.state, "skip_infra", False):
            task.cancel()
            await app.state.recorder.stop()
            await app.state.producer.stop()
        await dispose_engine()


def create_app(*, skip_infra: bool = False) -> FastAPI:
    app = FastAPI(title="MarketOps API", version="1.0.0", lifespan=lifespan,
                  description="Event-driven multi-agent trading operations (SIMULATED paper trading only).")
    app.state.skip_infra = skip_infra
    app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origins.split(","), allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    app.include_router(trading.router)
    app.include_router(operations.router)
    app.include_router(governance.router)

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        async with app.state.sessions() as s:
            await s.execute(text("select 1"))
        return {"status": "ok", "simulated": True, "llm_mode": app.state.settings.resolved_llm_mode}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await app.state.hub.connect(websocket)
        try:
            while True:
                await websocket.receive_text()  # keep-alive pings from the client
        except WebSocketDisconnect:
            app.state.hub.disconnect(websocket)

    return app


app = create_app()
