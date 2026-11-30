"""Risk Analysis Agent worker.

Consumes market-anomalies (evaluates the affected portfolio at once) and also re-evaluates every strategy on a timer
(RISK_EVAL_SECONDS), because exposure moves with fills and prices, not only with anomalies. Breaches come from the
deterministic engine; one ACTIVE alert per (strategy, type), re-alerted only when the severity escalates.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from app.adk.offline_model import facts_block
from app.agents.common import AgentWorker
from app.agents.risk_agent import offline
from app.agents.risk_agent.tools import build_tools, publish_alert
from app.core.ids import new_id
from app.events import topics
from app.events.schemas import SEVERITY_RANK, EventEnvelope, MarketAnomalyDetected, Severity
from app.models import Instrument, MarketAnomaly, Position, RiskAlert, RiskSnapshot, Strategy
from app.services.risk_calc import PositionView, StrategyLimits, check_limits, compute_strategy_risk

log = logging.getLogger("marketops.risk_agent")
INSTRUCTION = ("The deterministic risk engine detected a limit breach. Assess it with your tools and publish it "
               "(publish_risk_alert, once).")


class RiskAgentWorker(AgentWorker):
    agent_id = "risk_agent"
    package = "risk_agent"
    name = "Risk Analysis Agent"
    description = "Calculates exposure, P&L, drawdown and concentration deterministically; assesses limit breaches."
    topics = [topics.MARKET_ANOMALIES]

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.peaks: dict[str, float] = {}
        self.lock = asyncio.Lock()

    def tools(self) -> list[Any]:
        return build_tools(self.deps)

    def policy(self) -> Any:
        return offline.policy

    async def on_start(self) -> None:
        since = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        async with self.sessions() as s:
            rows = (await s.execute(select(RiskSnapshot.strategy_id, func.max(RiskSnapshot.equity))
                                    .where(RiskSnapshot.ts >= since).group_by(RiskSnapshot.strategy_id))).all()
        self.peaks = {sid: float(eq) for sid, eq in rows}

    async def handle(self, event: EventEnvelope) -> None:
        anomaly: MarketAnomalyDetected = event.typed()
        await self.evaluate(trigger=event, trigger_symbol=anomaly.symbol)

    async def background(self) -> None:
        while True:
            await asyncio.sleep(self.settings.risk_eval_seconds)
            try:
                await self.evaluate(snapshot=True)
            except Exception:  # noqa: BLE001
                log.exception("periodic risk evaluation failed")

    async def evaluate(self, *, trigger: EventEnvelope | None = None, trigger_symbol: str | None = None,
                       snapshot: bool = False) -> list[str]:
        new_alerts: list[tuple[str, dict[str, Any], str]] = []
        async with self.lock:
            async with self.sessions() as s, s.begin():
                strategies = (await s.execute(select(Strategy))).scalars().all()
                rows = (await s.execute(select(Position, Instrument.last_price)
                                        .join(Instrument, Instrument.symbol == Position.symbol))).all()
                by_strategy: dict[str, list[PositionView]] = {}
                for p, price in rows:
                    if p.quantity:
                        by_strategy.setdefault(p.strategy_id, []).append(
                            PositionView(p.symbol, p.quantity, float(p.avg_price), float(price), float(p.realized_pnl)))
                window = datetime.now(UTC) - timedelta(seconds=self.settings.anomaly_window_seconds)
                for strat in strategies:
                    positions = by_strategy.get(strat.id, [])
                    risk = compute_strategy_risk(float(strat.capital), positions, self.peaks.get(strat.id),
                                                 float(strat.max_exposure))
                    self.peaks[strat.id] = risk.peak_equity
                    if snapshot:
                        s.add(RiskSnapshot(strategy_id=strat.id, equity=Decimal(str(risk.equity)),
                                           gross_exposure=Decimal(str(risk.gross_exposure)),
                                           unrealized_pnl=Decimal(str(risk.unrealized_pnl)), drawdown_pct=risk.drawdown_pct,
                                           concentration_pct=risk.concentration_pct))
                    breaches = check_limits(risk, StrategyLimits(float(strat.max_exposure), strat.max_drawdown_pct,
                                                                 strat.max_concentration_pct))
                    active = {a.alert_type: a for a in (await s.execute(select(RiskAlert).where(
                        RiskAlert.strategy_id == strat.id, RiskAlert.status == "ACTIVE"))).scalars().all()}
                    now = datetime.now(UTC)
                    for t, a in active.items():
                        if t not in {b.alert_type for b in breaches}:
                            a.status, a.cleared_at = "CLEARED", now
                    symbols = sorted(p.symbol for p in positions)
                    for b in breaches:
                        prev = active.get(b.alert_type)
                        if prev is not None and SEVERITY_RANK[Severity(prev.severity)] >= SEVERITY_RANK[b.severity]:
                            continue
                        if prev is not None:
                            prev.status = "SUPERSEDED"
                        related = (await s.execute(select(MarketAnomaly).where(
                            MarketAnomaly.symbol.in_(symbols), MarketAnomaly.detected_at >= window)
                            .order_by(MarketAnomaly.detected_at.desc()))).scalars().all()
                        if trigger is not None and trigger_symbol in symbols:
                            corr = trigger.correlation_id
                        elif related:
                            corr = related[0].correlation_id
                        else:
                            corr = f"risk-{strat.id}-{now:%Y%m%d%H%M%S}"
                        affected = sorted(positions, key=lambda p: -abs(p.market_value))
                        alert = RiskAlert(
                            id=new_id("RSK"), strategy_id=strat.id, alert_type=b.alert_type, severity=b.severity.value,
                            metrics={"limit_value": b.limit_value, "current_value": b.current_value,
                                     "excess_value": b.excess_value, "excess_percent": b.excess_percent,
                                     "symbols": symbols, "equity": risk.equity, "peak_equity": risk.peak_equity,
                                     "drawdown_pct": risk.drawdown_pct, "gross_exposure": risk.gross_exposure,
                                     "utilization_pct": risk.utilization_pct, "unrealized_pnl": risk.unrealized_pnl},
                            affected_positions=[{"symbol": p.symbol, "quantity": p.quantity,
                                                 "market_value": round(p.market_value, 2),
                                                 "unrealized_pnl": round(p.unrealized_pnl, 2)} for p in affected],
                            related_anomaly_ids=[r.id for r in related[:5]], description=b.description,
                            status="ACTIVE", correlation_id=corr)
                        s.add(alert)
                        facts = {"alert_id": alert.id, "strategy_id": strat.id, "strategy_name": strat.name,
                                 "alert_type": b.alert_type, "severity": b.severity.value, "description": b.description,
                                 **alert.metrics, "top_symbol": risk.top_symbol,
                                 "affected_positions": alert.affected_positions,
                                 "related_anomaly_ids": alert.related_anomaly_ids, "simulated": True}
                        new_alerts.append((alert.id, facts, corr))
        for alert_id, facts, corr in new_alerts:
            await self._assess(alert_id, facts, corr, trigger)
        return [a for a, _, _ in new_alerts]

    async def _assess(self, alert_id: str, facts: dict[str, Any], corr: str, trigger: EventEnvelope | None) -> None:
        try:
            outcome = await self.runtime.run(f"{INSTRUCTION}\n{facts_block(facts)}", purpose="assess_risk_breach",
                                             trigger_event_id=trigger.event_id if trigger else None, correlation_id=corr)
            async with self.sessions() as s, s.begin():
                row = await s.get(RiskAlert, alert_id)
                if row is not None:
                    row.adk_run_id = outcome.run.id
        except Exception:  # noqa: BLE001 - the alert must still go out
            log.exception("risk assessment run failed; publishing the deterministic alert")
        finally:
            await publish_alert(self.deps, alert_id, None, "deterministic_fallback")
