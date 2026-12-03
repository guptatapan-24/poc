"""Read models shared by several routes."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Instrument, Position, RiskSnapshot, Strategy
from app.services.risk_calc import PositionView, compute_strategy_risk


async def strategies_with_risk(s: AsyncSession) -> list[dict[str, Any]]:
    strategies = (await s.execute(select(Strategy).order_by(Strategy.id))).scalars().all()
    rows = (await s.execute(select(Position, Instrument.last_price, Instrument.prev_close)
                            .join(Instrument, Instrument.symbol == Position.symbol))).all()
    peaks = dict((await s.execute(select(RiskSnapshot.strategy_id, func.max(RiskSnapshot.equity))
                                  .group_by(RiskSnapshot.strategy_id))).all())
    out = []
    for st in strategies:
        mine = [(p, float(price), float(prev)) for p, price, prev in rows if p.strategy_id == st.id and p.quantity]
        views = [PositionView(p.symbol, p.quantity, float(p.avg_price), price, float(p.realized_pnl)) for p, price, _ in mine]
        risk = compute_strategy_risk(float(st.capital), views, float(peaks[st.id]) if st.id in peaks else None,
                                     float(st.max_exposure))
        daily = sum(p.quantity * (price - prev) for p, price, prev in mine) + sum(float(p.realized_pnl) for p, _, _ in mine)
        out.append({"id": st.id, "name": st.name, "kind": st.kind, "description": st.description, "status": st.status, "mode": st.mode,
                    "capital": float(st.capital), "max_exposure": float(st.max_exposure),
                    "max_drawdown_pct": st.max_drawdown_pct, "max_concentration_pct": st.max_concentration_pct,
                    "gross_exposure": risk.gross_exposure, "utilization_pct": risk.utilization_pct,
                    "unrealized_pnl": risk.unrealized_pnl, "realized_pnl": risk.realized_pnl, "equity": risk.equity,
                    "peak_equity": risk.peak_equity, "drawdown_pct": risk.drawdown_pct,
                    "concentration_pct": risk.concentration_pct, "top_symbol": risk.top_symbol,
                    "daily_pnl": round(daily, 2),
                    "positions": [{"symbol": v.symbol, "quantity": v.quantity, "avg_price": v.avg_price, "price": v.price,
                                   "market_value": round(v.market_value, 2), "unrealized_pnl": round(v.unrealized_pnl, 2),
                                   "realized_pnl": v.realized_pnl} for v in views]})
    return out
