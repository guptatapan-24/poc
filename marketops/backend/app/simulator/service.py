"""The simulation engine process: market data feed + trading simulator + scenario control.

Publishes MarketTick to `market-events` and order lifecycle events to `order-events`; listens on
`simulation-control` for scenarios requested from the dashboard. Every generated record is marked SIMULATED.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.consumers.base import EventProcessor, KafkaEventConsumer, NonRetryableError
from app.core.config import Settings
from app.core.logging import log_fields
from app.database.seed import INSTRUMENTS
from app.events import topics
from app.events.schemas import EventEnvelope, MarketTick, ScenarioRequested, make_event
from app.models import Instrument, MarketData
from app.producers.producer import Publisher
from app.services.audit import audit
from app.simulator.market import MarketModel
from app.simulator.oms import TradingEngine

log = logging.getLogger("marketops.simulator")
SOURCE = "market-simulator"


class SimulationEngine:
    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession], publisher: Publisher) -> None:
        self.settings, self.sessions, self.publisher = settings, sessions, publisher
        self.model: MarketModel | None = None
        self.trading = TradingEngine(sessions, publisher, seed=settings.sim_seed,
                                     compliance_gate=settings.compliance_gate_enabled,
                                     phase_timeout_ticks=settings.rebalance_phase_timeout_ticks)
        self.running = settings.sim_autostart
        self.ticks = 0
        self._task: asyncio.Task[None] | None = None

    async def load(self) -> None:
        """Start from the last persisted prices, so a restart continues the session instead of jumping back."""
        async with self.sessions() as s:
            rows = (await s.execute(select(Instrument).where(Instrument.symbol.in_(self.settings.symbols)))).scalars().all()
        ref = {r.symbol: (float(r.last_price), INSTRUMENTS[r.symbol][3]) for r in rows}
        self.model = MarketModel(ref, seed=self.settings.sim_seed)
        for r in rows:
            self.model.symbols[r.symbol].prev_close = float(r.prev_close)

    async def tick_once(self) -> list[EventEnvelope]:
        assert self.model is not None
        ticks = self.model.step()
        now = datetime.now(UTC)
        events = []
        async with self.sessions() as s, s.begin():
            for t in ticks:
                ev = make_event("MarketTick", MarketTick(symbol=t.symbol, price=t.price, volume=t.volume, bid=t.bid,
                                                         ask=t.ask, prev_close=t.prev_close, scenario=t.scenario),
                                source=SOURCE, correlation_id=t.correlation_id or f"tick-{t.symbol}-{self.ticks}")
                events.append(ev)
                st = self.model.symbols[t.symbol]
                await s.execute(update(Instrument).where(Instrument.symbol == t.symbol).values(
                    last_price=Decimal(str(t.price)), day_high=Decimal(str(st.day_high)), day_low=Decimal(str(st.day_low)),
                    volume=st.cum_volume, scenario=t.scenario, updated_at=now))
                await s.execute(insert(MarketData).values(event_id=ev.event_id, symbol=t.symbol, price=Decimal(str(t.price)),
                                                          volume=t.volume, scenario=t.scenario, ts=ev.timestamp)
                                .on_conflict_do_nothing(index_elements=["event_id"]))
        for ev in events:
            await self.publisher.publish(ev, key=ev.payload["symbol"])
        corr = {t.symbol: t.correlation_id for t in ticks}
        await self.trading.on_tick({t.symbol: t.price for t in ticks}, corr)
        self.ticks += 1
        return events

    async def run(self) -> None:
        while True:
            started = asyncio.get_running_loop().time()
            if self.running:
                try:
                    await self.tick_once()
                except Exception:  # noqa: BLE001 - one bad tick must not stop the feed
                    log.exception("tick failed")
            elapsed = asyncio.get_running_loop().time() - started
            await asyncio.sleep(max(0.05, self.settings.sim_tick_seconds - elapsed))

    async def handle_control(self, event: EventEnvelope) -> None:
        req: ScenarioRequested = event.typed()
        assert self.model is not None
        if req.symbol and req.symbol not in self.model.symbols:
            raise NonRetryableError(f"unknown symbol {req.symbol}")
        corr = event.correlation_id
        if req.scenario == "start":
            self.running = True
        elif req.scenario == "stop":
            self.running = False
        elif req.scenario == "gateway_failure":
            self.trading.set_gateway("degraded", corr)
        elif req.scenario == "gateway_recovery":
            self.trading.set_gateway("normal")
        elif req.scenario == "poor_fills":
            self.trading.poor_fills = True
        elif req.scenario == "fills_normal":
            self.trading.poor_fills = False
        else:
            if req.scenario == "normal":
                self.trading.set_gateway("normal")
                self.trading.poor_fills = False
            # the dashboard's correlation id rides on every shaped tick: the chain is traceable from the button press
            self.model.apply(req.scenario, req.symbol, req.magnitude, req.duration_ticks, correlation_id=corr)
        async with self.sessions() as s, s.begin():
            audit(s, actor=req.requested_by, actor_type="human" if req.requested_by != "system" else "system",
                  action=f"SCENARIO_{req.scenario.upper()}", entity_type="simulation", entity_id=req.symbol or "ALL",
                  correlation_id=corr, magnitude=req.magnitude, duration_ticks=req.duration_ticks)
        log_fields(log, logging.INFO, "scenario applied", scenario=req.scenario, symbol=req.symbol)


async def run_simulator(settings: Settings, sessions: async_sessionmaker[AsyncSession], publisher: Publisher) -> None:
    engine = SimulationEngine(settings, sessions, publisher)
    await engine.load()
    processor = EventProcessor("simulator", engine.handle_control, sessions, publisher,
                               max_attempts=settings.consumer_max_attempts, backoff_seconds=settings.consumer_backoff_seconds)
    consumer = KafkaEventConsumer(processor, [topics.SIMULATION_CONTROL], "marketops-simulator", settings.kafka_bootstrap,
                                  offset_reset="latest")
    await consumer.start()
    try:
        await engine.run()
    finally:
        await consumer.stop()
