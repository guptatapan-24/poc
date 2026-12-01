"""Market Intelligence Agent worker: consumes market-events, detects deterministically, asks the ADK agent to interpret."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.adk.offline_model import facts_block
from app.agents.common import AgentWorker
from app.agents.market_agent import offline
from app.agents.market_agent.tools import build_tools, publish_anomaly
from app.core.ids import stable_id
from app.events import topics
from app.events.schemas import EventEnvelope, MarketTick, Severity
from app.models import MarketAnomaly, MarketData
from app.services.market_analytics import AnomalyDetector

INSTRUCTION = ("The deterministic detector flagged a market anomaly. Investigate it with your tools and publish it "
               "with your interpretation (publish_market_anomaly, once).")


class MarketAgentWorker(AgentWorker):
    agent_id = "market_agent"
    package = "market_agent"
    name = "Market Intelligence Agent"
    description = "Monitors simulated prices and volumes, detects abnormal moves deterministically, explains them."
    topics = [topics.MARKET_EVENTS]
    offset_reset = "latest"

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.detector = AnomalyDetector(self.settings.anomaly_window_seconds, self.settings.anomaly_cooldown_seconds)

    def tools(self) -> list[Any]:
        return build_tools(self.deps)

    def policy(self) -> Any:
        return offline.policy

    async def on_start(self) -> None:
        """Rebuild the rolling windows from stored ticks, so a restart does not blind the detector."""
        since = datetime.now(UTC) - timedelta(seconds=self.settings.anomaly_window_seconds)
        async with self.sessions() as s:
            rows = (await s.execute(select(MarketData.symbol, MarketData.ts, MarketData.price, MarketData.volume)
                                    .where(MarketData.ts >= since).order_by(MarketData.ts))).all()
            recent = (await s.execute(select(MarketAnomaly).where(MarketAnomaly.detected_at >= since)
                                      .order_by(MarketAnomaly.detected_at))).scalars().all()
        for sym, ts, price, volume in rows:
            self.detector.add(sym, ts.timestamp(), float(price), int(volume))
        for a in recent:  # what was already reported stays reported
            self.detector.remember(a.symbol, a.detected_at.timestamp(), Severity(a.severity), a.anomaly_type,
                                  (a.metrics or {}).get("price_change_percent") or 0.0)

    async def handle(self, event: EventEnvelope) -> None:
        tick: MarketTick = event.typed()
        finding = self.detector.observe(tick.symbol, event.timestamp.timestamp(), tick.price, tick.volume)
        if finding is None:
            return
        anomaly_id = stable_id("ANM", event.event_id, finding.anomaly_type)
        metrics = {"price_change_percent": finding.price_change_percent, "reference_price": finding.reference_price,
                   "price": finding.price, "volume_ratio": finding.volume_ratio,
                   "volatility_ratio": finding.volatility_ratio, "window_seconds": finding.window_seconds,
                   "signals": finding.signals, "scenario": tick.scenario}
        async with self.sessions() as s, s.begin():
            await s.execute(insert(MarketAnomaly).values(
                id=anomaly_id, symbol=tick.symbol, anomaly_type=finding.anomaly_type, severity=finding.severity.value,
                metrics=metrics, description=finding.description, status="DETECTED", trigger_event_id=event.event_id,
                correlation_id=event.correlation_id).on_conflict_do_nothing(index_elements=["id"]))
            status = (await s.execute(select(MarketAnomaly.status).where(MarketAnomaly.id == anomaly_id))).scalar_one()
        if status == "PUBLISHED":
            return
        facts = {"anomaly_id": anomaly_id, "symbol": tick.symbol, "anomaly_type": finding.anomaly_type,
                 "severity": finding.severity.value, "description": finding.description, **metrics,
                 "simulated": True}
        try:
            outcome = await self.runtime.run(f"{INSTRUCTION}\n{facts_block(facts)}", purpose="interpret_anomaly",
                                             trigger_event_id=event.event_id, correlation_id=event.correlation_id)
            async with self.sessions() as s, s.begin():
                await s.execute(MarketAnomaly.__table__.update().where(MarketAnomaly.id == anomaly_id)
                                .values(adk_run_id=outcome.run.id))
        finally:
            # The pipeline never depends on the model: if it did not publish, publish the deterministic finding.
            await publish_anomaly(self.deps, anomaly_id, None, "deterministic_fallback")
