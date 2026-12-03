"""Dashboard, market, portfolio, risk, orders and execution read APIs, and the simulation controls."""

from __future__ import annotations

import statistics
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user, db
from app.api.queries import strategies_with_risk
from app.api.serialize import row, rows
from app.events.schemas import ScenarioRequested, make_event
from app.models import (AgentRecord, Execution, ExecutionAlert, Incident, Instrument, MarketAnomaly, MarketData, Order,
                        RiskAlert, User)
from app.services.market_analytics import log_returns

router = APIRouter(prefix="/api")
OPEN = ("NEW", "PENDING", "PARTIALLY_FILLED")


def agent_health(a: AgentRecord) -> str:
    if a.last_heartbeat is None or a.status == "STOPPED":
        return "DOWN"
    age = (datetime.now(UTC) - a.last_heartbeat).total_seconds()
    return "HEALTHY" if age < 30 else ("STALE" if age < 90 else "DOWN")


# ---- dashboard ---------------------------------------------------------------------------------------------------
@router.get("/dashboard/overview")
async def overview(request: Request, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    strategies = await strategies_with_risk(s)
    open_orders = (await s.execute(select(func.count()).where(Order.status.in_(OPEN)))).scalar_one()
    active_incidents = (await s.execute(select(func.count()).where(
        Incident.status.in_(("OPEN", "INVESTIGATING", "AWAITING_APPROVAL"))))).scalar_one()
    critical_alerts = (await s.execute(select(func.count()).where(
        RiskAlert.status == "ACTIVE", RiskAlert.severity.in_(("HIGH", "CRITICAL"))))).scalar_one()
    pending_approvals = (await s.execute(text("select count(*) from approvals where status='PENDING'"))).scalar_one()
    agents = (await s.execute(select(AgentRecord).order_by(AgentRecord.id))).scalars().all()
    last_tick = (await s.execute(select(func.max(Instrument.updated_at)))).scalar_one()
    return {
        "simulated": True,
        "portfolio_value": round(sum(x["gross_exposure"] for x in strategies), 2),
        "total_equity": round(sum(x["equity"] for x in strategies), 2),
        "daily_pnl": round(sum(x["daily_pnl"] for x in strategies), 2),
        "unrealized_pnl": round(sum(x["unrealized_pnl"] for x in strategies), 2),
        "active_strategies": sum(1 for x in strategies if x["status"] == "ACTIVE"),
        "total_strategies": len(strategies),
        "open_orders": open_orders, "active_incidents": active_incidents, "critical_risk_alerts": critical_alerts,
        "pending_approvals": pending_approvals,
        "simulator": {"last_tick": last_tick.isoformat() if last_tick else None,
                      "live": bool(last_tick and (datetime.now(UTC) - last_tick).total_seconds() < 10)},
        "llm_mode": request.app.state.settings.resolved_llm_mode,
        "agents": [{"id": a.id, "name": a.name, "status": a.status, "health": agent_health(a), "llm_mode": a.llm_mode,
                    "last_execution_at": a.last_execution_at.isoformat() if a.last_execution_at else None} for a in agents],
    }


@router.get("/dashboard/metrics")
async def metrics(minutes: int = 30, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(minutes=max(1, min(240, minutes)))
    equity = (await s.execute(text(
        "select ts, sum(equity) as equity, sum(gross_exposure) as exposure, sum(unrealized_pnl) as pnl "
        "from risk_snapshots where ts >= :since group by ts order by ts"), {"since": since})).all()
    step = max(1, len(equity) // 240)
    instruments = (await s.execute(select(Instrument).order_by(Instrument.symbol))).scalars().all()
    by_sev = dict((await s.execute(select(RiskAlert.severity, func.count()).where(RiskAlert.created_at >= since)
                                   .group_by(RiskAlert.severity))).all())
    inc_sev = dict((await s.execute(select(Incident.severity, func.count()).where(Incident.created_at >= since)
                                    .group_by(Incident.severity))).all())
    orders = dict((await s.execute(select(Order.status, func.count()).where(Order.submitted_at >= since)
                                   .group_by(Order.status))).all())
    strategies = await strategies_with_risk(s)
    return {
        "portfolio_series": [{"ts": r.ts.isoformat(), "equity": float(r.equity), "exposure": float(r.exposure),
                              "unrealized_pnl": float(r.pnl)} for r in equity[::step]],
        "market_movement": [{"symbol": i.symbol, "change_percent": round((float(i.last_price) - float(i.prev_close))
                                                                         / float(i.prev_close) * 100, 3)} for i in instruments],
        "risk_distribution": [{"severity": k, "risk_alerts": by_sev.get(k, 0), "incidents": inc_sev.get(k, 0)}
                              for k in ("LOW", "MEDIUM", "HIGH", "CRITICAL")],
        "exposure_by_strategy": [{"strategy": x["id"], "name": x["name"], "exposure": x["gross_exposure"],
                                  "limit": x["max_exposure"]} for x in strategies],
        "order_status": [{"status": k, "count": v} for k, v in sorted(orders.items())],
    }


# ---- market ------------------------------------------------------------------------------------------------------
@router.get("/market/prices")
async def prices(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    instruments = (await s.execute(select(Instrument).order_by(Instrument.symbol))).scalars().all()
    since = datetime.now(UTC) - timedelta(minutes=5)
    hist = (await s.execute(select(MarketData.symbol, MarketData.price).where(MarketData.ts >= since)
                            .order_by(MarketData.ts))).all()
    series: dict[str, list[float]] = {}
    for sym, p in hist:
        series.setdefault(sym, []).append(float(p))
    out = []
    for i in instruments:
        pts = series.get(i.symbol, [])
        r = log_returns(pts)
        vol = statistics.stdev(r) * 100 if len(r) > 2 else 0.0
        last, prev = float(i.last_price), float(i.prev_close)
        out.append({**row(i), "change": round(last - prev, 2), "change_percent": round((last - prev) / prev * 100, 3),
                    "volatility_percent": round(vol, 4), "sparkline": pts[-90:], "simulated": True})
    return out


@router.get("/market/history/{symbol}")
async def history(symbol: str, minutes: int = 15, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(minutes=max(1, min(240, minutes)))
    data = (await s.execute(select(MarketData.ts, MarketData.price, MarketData.volume, MarketData.scenario).where(
        MarketData.symbol == symbol.upper(), MarketData.ts >= since).order_by(MarketData.ts))).all()
    return [{"ts": d.ts.isoformat(), "price": float(d.price), "volume": d.volume, "scenario": d.scenario} for d in data]


@router.get("/market/anomalies")
async def anomalies(limit: int = 100, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return rows((await s.execute(select(MarketAnomaly).order_by(MarketAnomaly.detected_at.desc())
                                 .limit(min(limit, 500)))).scalars().all())


class ScenarioBody(BaseModel):
    symbol: str | None = None
    magnitude: float | None = None
    duration_ticks: int | None = None


SCENARIOS = {"crash": "crash", "normal": "normal", "volume-spike": "volume_spike", "high-volatility": "high_volatility",
             "downtrend": "downtrend", "recovery": "recovery", "gateway-failure": "gateway_failure",
             "gateway-recovery": "gateway_recovery", "start": "start", "stop": "stop", "poor-fills": "poor_fills",
             "fills-normal": "fills_normal"}


@router.post("/market/simulate/{scenario}", status_code=202)
async def simulate(scenario: str, request: Request, body: ScenarioBody | None = None,
                   user: User = Depends(current_user)) -> dict[str, Any]:
    if scenario not in SCENARIOS:
        raise HTTPException(404, {"error": "unknown_scenario", "detail": f"Use one of {sorted(SCENARIOS)}."})
    body = body or ScenarioBody()
    if scenario in ("crash", "recovery", "downtrend", "volume-spike") and not body.symbol:
        body.symbol = "RELIANCE"
    symbols = request.app.state.settings.symbols
    if body.symbol and body.symbol.upper() not in symbols:
        raise HTTPException(422, {"error": "unknown_symbol", "detail": f"Simulated symbols: {symbols}"})
    req = ScenarioRequested(scenario=SCENARIOS[scenario], symbol=body.symbol.upper() if body.symbol else None,  # type: ignore[arg-type]
                            magnitude=body.magnitude, duration_ticks=body.duration_ticks, requested_by=user.username)
    event = make_event("ScenarioRequested", req, source="dashboard",
                       correlation_id=f"scn-{SCENARIOS[scenario]}-{datetime.now(UTC):%H%M%S}-{(body.symbol or 'all').lower()}")
    await request.app.state.producer.publish(event, key=req.symbol or "ALL")
    return {"accepted": True, "event_id": event.event_id, "correlation_id": event.correlation_id, **req.model_dump()}


# ---- portfolio and risk ------------------------------------------------------------------------------------------
@router.get("/portfolio")
async def portfolio(s: AsyncSession = Depends(db)) -> dict[str, Any]:
    strategies = await strategies_with_risk(s)
    return {"id": "PF-001", "name": "MarketOps Paper Portfolio (simulated)", "currency": "INR", "simulated": True,
            "gross_exposure": round(sum(x["gross_exposure"] for x in strategies), 2),
            "equity": round(sum(x["equity"] for x in strategies), 2),
            "unrealized_pnl": round(sum(x["unrealized_pnl"] for x in strategies), 2),
            "realized_pnl": round(sum(x["realized_pnl"] for x in strategies), 2),
            "daily_pnl": round(sum(x["daily_pnl"] for x in strategies), 2), "strategies": strategies}


@router.get("/portfolio/positions")
async def positions(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return [{"strategy_id": st["id"], "strategy": st["name"], **p} for st in await strategies_with_risk(s)
            for p in st["positions"]]


@router.get("/portfolio/risk")
async def portfolio_risk(minutes: int = 30, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(minutes=max(1, min(240, minutes)))
    snaps = (await s.execute(text(
        "select strategy_id, ts, equity, gross_exposure, drawdown_pct from risk_snapshots where ts >= :since order by ts"),
        {"since": since})).all()
    series: dict[str, list[dict[str, Any]]] = {}
    for r in snaps:
        series.setdefault(r.strategy_id, []).append({"ts": r.ts.isoformat(), "equity": float(r.equity),
                                                     "exposure": float(r.gross_exposure), "drawdown_pct": r.drawdown_pct})
    for k, v in series.items():
        step = max(1, len(v) // 200)
        series[k] = v[::step]
    alerts = (await s.execute(select(RiskAlert).order_by(RiskAlert.created_at.desc()).limit(100))).scalars().all()
    return {"strategies": await strategies_with_risk(s), "series": series, "alerts": rows(alerts)}


# ---- orders and execution ----------------------------------------------------------------------------------------
@router.get("/orders")
async def orders(status: str | None = None, strategy_id: str | None = None, limit: int = 200,
                 s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(Order).order_by(Order.submitted_at.desc()).limit(min(limit, 1000))
    if status:
        q = q.where(Order.status.in_(status.upper().split(",")))
    if strategy_id:
        q = q.where(Order.strategy_id == strategy_id)
    now = datetime.now(UTC)
    out = []
    for o in (await s.execute(q)).scalars().all():
        ref = o.last_fill_at if o.status == "PARTIALLY_FILLED" and o.last_fill_at else o.submitted_at
        out.append({**row(o), "pending_quantity": o.quantity - o.filled_quantity if o.status in OPEN else 0,
                    "age_seconds": round((now - ref).total_seconds(), 1) if o.status in OPEN else None,
                    "simulated": True})
    return out


@router.get("/orders/{order_id}")
async def order(order_id: str, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    o = await s.get(Order, order_id)
    if o is None:
        raise HTTPException(404, {"error": "not_found"})
    fills = (await s.execute(select(Execution).where(Execution.order_id == order_id).order_by(Execution.executed_at))).scalars().all()
    alerts = (await s.execute(select(ExecutionAlert).where(ExecutionAlert.order_id == order_id))).scalars().all()
    return {**row(o), "executions": rows(fills), "alerts": rows(alerts), "simulated": True}


@router.get("/execution/alerts")
async def execution_alerts(limit: int = 100, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return rows((await s.execute(select(ExecutionAlert).order_by(ExecutionAlert.created_at.desc())
                                 .limit(min(limit, 500)))).scalars().all())


@router.get("/execution/summary")
async def execution_summary(s: AsyncSession = Depends(db)) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(minutes=5)
    by_status = dict((await s.execute(select(Order.status, func.count()).where(Order.updated_at >= since)
                                      .group_by(Order.status))).all())
    working = (await s.execute(select(func.count()).where(Order.status.in_(OPEN)))).scalar_one()
    terminal = sum(v for k, v in by_status.items() if k in ("FILLED", "REJECTED", "CANCELLED"))
    return {"window_minutes": 5, "by_status": by_status, "working_orders": working,
            "rejection_rate_percent": round(by_status.get("REJECTED", 0) / terminal * 100, 1) if terminal else 0.0}
