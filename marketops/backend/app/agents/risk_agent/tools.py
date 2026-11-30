"""Risk agent tools: portfolio:read, market:read and risk:write, enforced by the ADK."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from adk import requires
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select

from app.agents.common import ToolDeps, dumps, restricted_tools
from app.events.schemas import AffectedPosition, RiskAlertPayload, Severity, make_event
from app.models import Instrument, MarketAnomaly, Order, Position, RiskAlert, Strategy
from app.services.audit import audit
from app.services.risk_calc import PositionView, compute_strategy_risk


class RiskAssessment(BaseModel):
    alert_id: str
    assessment: str = Field(min_length=20, max_length=2000)
    recommended_mitigation: str = Field(min_length=5, max_length=600)


async def strategy_risk(deps: ToolDeps, strategy_id: str) -> dict:
    async with deps.sessions() as s:
        strat = await s.get(Strategy, strategy_id)
        if strat is None:
            return {"error": f"unknown strategy {strategy_id}"}
        rows = (await s.execute(select(Position, Instrument.last_price).join(Instrument, Instrument.symbol == Position.symbol)
                                .where(Position.strategy_id == strategy_id))).all()
        open_orders = (await s.execute(select(Order.id, Order.symbol, Order.side, Order.quantity, Order.filled_quantity,
                                              Order.status).where(Order.strategy_id == strategy_id,
                                                                  Order.status.in_(("NEW", "PENDING", "PARTIALLY_FILLED"))))).all()
    positions = [PositionView(p.symbol, p.quantity, float(p.avg_price), float(price), float(p.realized_pnl)) for p, price in rows]
    risk = compute_strategy_risk(float(strat.capital), positions, None, float(strat.max_exposure))
    return {"strategy_id": strat.id, "name": strat.name, "status": strat.status, "capital": float(strat.capital),
            "limits": {"max_exposure": float(strat.max_exposure), "max_drawdown_pct": strat.max_drawdown_pct,
                       "max_concentration_pct": strat.max_concentration_pct},
            "gross_exposure": risk.gross_exposure, "utilization_pct": risk.utilization_pct,
            "unrealized_pnl": risk.unrealized_pnl, "realized_pnl": risk.realized_pnl,
            "concentration_pct": risk.concentration_pct, "top_symbol": risk.top_symbol,
            "positions": [{"symbol": p.symbol, "quantity": p.quantity, "avg_price": p.avg_price, "price": p.price,
                           "market_value": round(p.market_value, 2), "unrealized_pnl": round(p.unrealized_pnl, 2)}
                          for p in positions],
            "open_orders": [dict(o._mapping) for o in open_orders], "simulated": True}


def risk_event(row: RiskAlert, strategy_name: str, a: RiskAssessment | None, source: str):
    m = row.metrics or {}
    payload = RiskAlertPayload(
        alert_id=row.id, strategy_id=row.strategy_id, strategy_name=strategy_name, alert_type=row.alert_type,  # type: ignore[arg-type]
        severity=Severity(row.severity), limit_value=m["limit_value"], current_value=m["current_value"],
        excess_value=m["excess_value"], excess_percent=m["excess_percent"],
        affected_positions=[AffectedPosition(**p) for p in row.affected_positions],
        related_anomaly_ids=row.related_anomaly_ids, symbols=m.get("symbols", []), description=row.description,
        assessment=a.assessment if a else None, recommended_mitigation=a.recommended_mitigation if a else None,
        analysis_source=source)
    return make_event("RiskAlert", payload, source="risk_agent", correlation_id=row.correlation_id)


async def publish_alert(deps: ToolDeps, alert_id: str, a: RiskAssessment | None, source: str) -> str:
    async with deps.sessions() as s, s.begin():
        row = (await s.execute(select(RiskAlert).where(RiskAlert.id == alert_id).with_for_update())).scalar_one_or_none()
        if row is None:
            return dumps({"error": f"unknown alert_id {alert_id}"})
        if row.published:
            return dumps({"status": "already_published", "alert_id": alert_id})
        strat = await s.get(Strategy, row.strategy_id)
        if a is not None:
            row.assessment = a.model_dump()
        row.analysis_source, row.published = source, True
        event = risk_event(row, strat.name if strat else row.strategy_id, a, source)
        audit(s, actor="risk_agent", actor_type="agent", action="RISK_ALERT_PUBLISHED", entity_type="risk_alert",
              entity_id=row.id, correlation_id=row.correlation_id, severity=row.severity, alert_type=row.alert_type)
        await deps.publisher.publish(event, key=row.strategy_id)
    return dumps({"status": "published", "alert_id": alert_id, "event_id": event.event_id})


def build_tools(deps: ToolDeps) -> list:
    @requires("portfolio:read")
    async def get_strategy_exposure(strategy_id: str) -> str:
        """A strategy's limits, gross exposure, utilisation, P&L, concentration, positions and open orders."""
        return dumps(await strategy_risk(deps, strategy_id))

    @requires("market:read")
    async def get_recent_anomalies(symbol: str, minutes: int = 15) -> str:
        """Market anomalies published for a symbol in the last N minutes."""
        since = datetime.now(UTC) - timedelta(minutes=max(1, min(120, minutes)))
        async with deps.sessions() as s:
            rows = (await s.execute(select(MarketAnomaly).where(MarketAnomaly.symbol == symbol.upper(),
                                                                MarketAnomaly.detected_at >= since)
                                    .order_by(MarketAnomaly.detected_at.desc()).limit(10))).scalars().all()
        return dumps([{"anomaly_id": r.id, "type": r.anomaly_type, "severity": r.severity, "description": r.description,
                       "price_change_percent": (r.metrics or {}).get("price_change_percent"),
                       "detected_at": r.detected_at} for r in rows])

    @requires("risk:write")
    async def publish_risk_alert(alert_id: str, assessment: str, recommended_mitigation: str) -> str:
        """Publish the RiskAlert event for a detected breach with your assessment. Call once."""
        try:
            a = RiskAssessment(alert_id=alert_id, assessment=assessment, recommended_mitigation=recommended_mitigation)
        except ValidationError as e:
            return dumps({"error": "invalid assessment", "details": e.errors(include_url=False)[:3]})
        return await publish_alert(deps, alert_id, a, deps.analysis_source)

    return [get_strategy_exposure, get_recent_anomalies, publish_risk_alert, *restricted_tools(deps)]
