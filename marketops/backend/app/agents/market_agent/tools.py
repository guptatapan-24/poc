"""Market agent tools. Read tools need market:read; publishing needs market:write (enforced by the ADK)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from adk import requires
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select

from app.agents.common import ToolDeps, dumps, restricted_tools
from app.events.schemas import MarketAnomalyDetected, Severity, make_event
from app.models import Instrument, MarketAnomaly, MarketData
from app.services.audit import audit


class AnomalyAnalysis(BaseModel):
    """What the model may contribute. Validated before anything is stored or published."""
    anomaly_id: str
    interpretation: str = Field(min_length=20, max_length=2000)
    likely_drivers: list[str] = Field(default_factory=list, max_length=6)
    confidence: Literal["low", "medium", "high"] = "medium"

    @field_validator("confidence", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v


def anomaly_event(row: MarketAnomaly, analysis: AnomalyAnalysis | None, source: str):
    m = row.metrics or {}
    payload = MarketAnomalyDetected(
        anomaly_id=row.id, symbol=row.symbol, anomaly_type=row.anomaly_type, severity=Severity(row.severity),  # type: ignore[arg-type]
        price_change_percent=m.get("price_change_percent"), window_seconds=m.get("window_seconds", 600),
        volume_ratio=m.get("volume_ratio"), volatility_ratio=m.get("volatility_ratio"), description=row.description,
        interpretation=analysis.interpretation if analysis else None,
        likely_drivers=analysis.likely_drivers if analysis else [], analysis_source=source)
    return make_event("MarketAnomalyDetected", payload, source="market_agent", correlation_id=row.correlation_id)


async def publish_anomaly(deps: ToolDeps, anomaly_id: str, analysis: AnomalyAnalysis | None, source: str) -> str:
    """Publish once. Shared by the tool (with the model's analysis) and the worker's deterministic fallback."""
    async with deps.sessions() as s, s.begin():
        row = (await s.execute(select(MarketAnomaly).where(MarketAnomaly.id == anomaly_id).with_for_update())).scalar_one_or_none()
        if row is None:
            return dumps({"error": f"unknown anomaly_id {anomaly_id}"})
        if row.status == "PUBLISHED":
            return dumps({"status": "already_published", "anomaly_id": anomaly_id})
        if analysis is not None:
            row.interpretation = analysis.interpretation
            row.analysis = analysis.model_dump()
        row.analysis_source = source
        row.status = "PUBLISHED"
        event = anomaly_event(row, analysis, source)
        audit(s, actor="market_agent", actor_type="agent", action="MARKET_ANOMALY_PUBLISHED", entity_type="market_anomaly",
              entity_id=row.id, correlation_id=row.correlation_id, severity=row.severity, analysis_source=source)
        await deps.publisher.publish(event, key=row.symbol)  # inside the transaction: no "published" mark without it
    return dumps({"status": "published", "anomaly_id": anomaly_id, "event_id": event.event_id})


def build_tools(deps: ToolDeps) -> list:
    @requires("market:read")
    async def get_market_snapshot(symbol: str) -> str:
        """Current simulated quote for a symbol: last price, previous close, day range, volume, active scenario."""
        async with deps.sessions() as s:
            row = await s.get(Instrument, symbol.upper())
        if row is None:
            return dumps({"error": f"unknown symbol {symbol}"})
        last, prev = float(row.last_price), float(row.prev_close)
        return dumps({"symbol": row.symbol, "name": row.name, "sector": row.sector, "last_price": last,
                      "prev_close": prev, "day_change_percent": round((last - prev) / prev * 100, 3),
                      "day_high": float(row.day_high), "day_low": float(row.day_low), "volume": row.volume,
                      "simulated": True})

    @requires("market:read")
    async def get_price_history(symbol: str, minutes: int = 10) -> str:
        """Summary of a symbol's simulated ticks over the last N minutes (max 60): first, last, high, low, change,
        total volume and the last 15 prices."""
        since = datetime.now(UTC) - timedelta(minutes=max(1, min(60, minutes)))
        async with deps.sessions() as s:
            rows = (await s.execute(select(MarketData.price, MarketData.volume).where(
                MarketData.symbol == symbol.upper(), MarketData.ts >= since).order_by(MarketData.ts))).all()
        if not rows:
            return dumps({"symbol": symbol, "samples": 0})
        prices = [float(p) for p, _ in rows]
        return dumps({"symbol": symbol.upper(), "samples": len(prices), "first": prices[0], "last": prices[-1],
                      "high": max(prices), "low": min(prices),
                      "change_percent": round((prices[-1] - prices[0]) / prices[0] * 100, 3),
                      "total_volume": sum(int(v) for _, v in rows), "recent_prices": prices[-15:]})

    @requires("market:write")
    async def publish_market_anomaly(anomaly_id: str, interpretation: str, likely_drivers: list[str],
                                     confidence: str = "medium") -> str:
        """Publish the MarketAnomalyDetected event for a detected anomaly, with your interpretation. Call once."""
        try:
            analysis = AnomalyAnalysis(anomaly_id=anomaly_id, interpretation=interpretation,
                                       likely_drivers=likely_drivers, confidence=confidence)  # type: ignore[arg-type]
        except ValidationError as e:
            return dumps({"error": "invalid analysis", "details": e.errors(include_url=False)[:3]})
        return await publish_anomaly(deps, anomaly_id, analysis, deps.analysis_source)

    return [get_market_snapshot, get_price_history, publish_market_anomaly, *restricted_tools(deps)]
