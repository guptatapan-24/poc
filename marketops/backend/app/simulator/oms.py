"""Simulated order management system and exchange gateway (paper trading only, no broker connection).

Each tick: the gateway acknowledges or rejects new orders and fills working ones (fully or partially), then every
ACTIVE strategy may submit new orders. PAUSED and HALTED strategies submit nothing; CANCELLED orders are never filled.
The Action Service changes strategy/order state in PostgreSQL; this engine re-reads it every tick, so an approved
action takes effect on the next tick.
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.events.schemas import EventEnvelope, OrderEventPayload, PortfolioPayload, make_event
from app.models import Execution, Order, Position, RebalancePlan, RebalanceRun, Strategy
from app.producers.producer import Publisher

log = logging.getLogger("marketops.oms")
OPEN_STATUSES = ("NEW", "PENDING", "PARTIALLY_FILLED")
FILL_RATIO_THRESHOLD = 0.95  # framework §6.5: buys are released only once sells reach this fill ratio
SOURCE = "trading-simulator"


def q(value: float | Decimal, places: str = "0.0001") -> Decimal:
    return Decimal(str(value)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


@dataclass
class PositionState:
    quantity: int
    avg_price: Decimal
    realized_pnl: Decimal


def apply_fill(pos: PositionState, side: str, qty: int, price: Decimal) -> PositionState:
    """Average-cost position accounting. Buys move the average; sells realise P&L against it (long-only book)."""
    if side == "BUY":
        new_qty = pos.quantity + qty
        avg = (pos.avg_price * pos.quantity + price * qty) / new_qty if new_qty else Decimal(0)
        return PositionState(new_qty, q(avg), pos.realized_pnl)
    sold = min(qty, pos.quantity)
    realized = pos.realized_pnl + (price - pos.avg_price) * sold
    new_qty = pos.quantity - sold
    return PositionState(new_qty, pos.avg_price if new_qty else Decimal(0), q(realized, "0.01"))


class TradingEngine:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], publisher: Publisher, *, seed: int | None = None,
                 compliance_gate: bool = True, phase_timeout_ticks: int = 90) -> None:
        self.sessions, self.publisher = sessions, publisher
        self.rng = random.Random(None if seed is None else seed + 1)
        self.gateway_mode = "normal"          # normal | degraded
        self.gateway_corr: str | None = None
        self.stuck: set[str] = set()          # orders the simulated venue silently stopped working
        self.mr_refs: dict[tuple[str, str], float] = {}
        self.base_qty: dict[tuple[str, str], int] = {}
        self.natural_stuck_rate = 0.004
        self.compliance_gate = compliance_gate      # NEW orders reach the venue only once compliance CLEARED them
        self.phase_timeout_ticks = phase_timeout_ticks
        self.poor_fills = False                     # scenario: fills with adverse slippage (surveillance demo)

    def set_gateway(self, mode: str, correlation_id: str | None = None) -> None:
        self.gateway_mode = mode
        self.gateway_corr = correlation_id if mode == "degraded" else None
        if mode == "normal":
            self.stuck.clear()

    async def on_tick(self, prices: dict[str, float], corr: dict[str, str | None]) -> list[EventEnvelope]:
        out: list[tuple[EventEnvelope, str]] = []
        now = datetime.now(UTC)
        async with self.sessions() as s, s.begin():
            orders = (await s.execute(select(Order).where(Order.status.in_(OPEN_STATUSES)).order_by(Order.submitted_at)
                                      .with_for_update(skip_locked=True))).scalars().all()
            for order in orders:
                ev = await self._work(s, order, prices, now)
                if ev:
                    out.append((self._event(ev, order, corr), order.id))
            out.extend(await self._advance_rebalances(s, prices, now, corr))
            strategies = (await s.execute(select(Strategy).where(Strategy.status == "ACTIVE"))).scalars().all()
            positions = (await s.execute(select(Position))).scalars().all()
            by_key = {(p.strategy_id, p.symbol): p for p in positions}
            open_count: dict[tuple[str, str], int] = {}
            for o in orders:
                if o.status in OPEN_STATUSES:
                    open_count[(o.strategy_id, o.symbol)] = open_count.get((o.strategy_id, o.symbol), 0) + 1
            for strat in strategies:
                for order in self._decide(strat, prices, by_key, open_count):
                    s.add(order)
                    await s.flush()
                    out.append((self._event("OrderSubmitted", order, corr), order.id))
        for ev, key in out:
            await self.publisher.publish(ev, key=key)
        return [e for e, _ in out]

    # ---- the venue -----------------------------------------------------------------------------------------------
    async def _work(self, s: AsyncSession, order: Order, prices: dict[str, float], now: datetime) -> str | None:
        rng = self.rng
        price = prices.get(order.symbol)
        if price is None:
            return None
        if order.status == "NEW" and self.compliance_gate and order.compliance_status != "CLEARED":
            return None  # waiting for the Compliance Agent (or held by it)
        if order.status == "NEW":
            reject_p = 0.35 if self.gateway_mode == "degraded" else 0.03
            if rng.random() < reject_p:
                order.status = "REJECTED"
                order.reject_reason = ("GATEWAY_TIMEOUT" if self.gateway_mode == "degraded"
                                       else rng.choice(["PRICE_BAND_BREACH", "INSUFFICIENT_MARGIN"]))
                order.updated_at = now
                return "OrderRejected"
            order.status, order.updated_at = "PENDING", now
            if self.gateway_mode == "degraded" or rng.random() < self.natural_stuck_rate:
                self.stuck.add(order.id)
            return "OrderAccepted"
        if self.gateway_mode == "degraded" or order.id in self.stuck or rng.random() > 0.7:
            return None
        remaining = order.quantity - order.filled_quantity
        if order.filled_quantity == 0 and remaining > 4 and rng.random() < 0.15:
            fill_qty = max(1, int(remaining * rng.uniform(0.3, 0.7)))
        else:
            fill_qty = remaining
        adverse = rng.uniform(0.006, 0.012) if self.poor_fills else rng.uniform(0, 0.0005)
        slip = 1 + (adverse if order.side == "BUY" else -adverse)
        fill_price = q(price * slip, "0.01")
        crossed = fill_price > order.limit_price if order.side == "BUY" else fill_price < order.limit_price
        if crossed and not self.poor_fills:
            return None  # a limit order rests until the market is back within its limit (poor_fills ignores this)
        prev_value = (order.avg_fill_price or Decimal(0)) * order.filled_quantity
        order.filled_quantity += fill_qty
        order.avg_fill_price = q((prev_value + fill_price * fill_qty) / order.filled_quantity)
        order.status = "FILLED" if order.filled_quantity >= order.quantity else "PARTIALLY_FILLED"
        order.updated_at = order.last_fill_at = now
        s.add(Execution(id=f"EXE-{uuid.uuid4().hex[:14].upper()}", order_id=order.id, quantity=fill_qty, price=fill_price))
        pos = (await s.execute(select(Position).where(Position.strategy_id == order.strategy_id,
                                                      Position.symbol == order.symbol).with_for_update())).scalar_one_or_none()
        if pos is None:
            pos = Position(strategy_id=order.strategy_id, symbol=order.symbol, quantity=0, avg_price=Decimal(0),
                           realized_pnl=Decimal(0))
            s.add(pos)
        new = apply_fill(PositionState(pos.quantity, Decimal(pos.avg_price), Decimal(pos.realized_pnl)), order.side,
                         fill_qty, fill_price)
        pos.quantity, pos.avg_price, pos.realized_pnl, pos.updated_at = new.quantity, new.avg_price, new.realized_pnl, now
        order._fill = (fill_qty, float(fill_price))  # type: ignore[attr-defined]
        return "OrderFilled" if order.status == "FILLED" else "OrderPartiallyFilled"

    # ---- the strategies ------------------------------------------------------------------------------------------
    def _decide(self, strat: Strategy, prices: dict[str, float], positions: dict[tuple[str, str], Position],
                open_count: dict[tuple[str, str], int]) -> list[Order]:
        out = []
        for sym in strat.symbols:
            price = prices.get(sym)
            pos = positions.get((strat.id, sym))
            if price is None:
                continue
            held = pos.quantity if pos else 0
            key = (strat.id, sym)
            self.base_qty.setdefault(key, held)
            if open_count.get(key, 0) >= 2:
                continue
            if strat.kind == "model_portfolio":
                continue  # trades only through approved rebalance runs
            if strat.kind == "mean_reversion":
                ref = self.mr_refs.setdefault(key, price)
                if price <= ref * 0.99:            # buy the dip, in steps of 1 %
                    out.append(self._order(strat.id, sym, "BUY", 60, price))
                    self.mr_refs[key] = price
                elif price >= ref * 1.01:
                    self.mr_refs[key] = price
                    if held > self.base_qty[key]:
                        out.append(self._order(strat.id, sym, "SELL", min(60, held - self.base_qty[key]), price))
                continue
            if self.rng.random() < 0.025:      # small rebalancing trades around the target holding
                side = "BUY" if held <= self.base_qty[key] else "SELL"
                qty = self.rng.randint(5, 20)
                if side == "SELL":
                    qty = min(qty, held)
                if qty > 0:
                    out.append(self._order(strat.id, sym, side, qty, price))
        return out

    def _order(self, strategy_id: str, symbol: str, side: str, qty: int, price: float, *,
               rebalance_run_id: str | None = None, band: float = 0.002) -> Order:
        limit = price * (1 + band if side == "BUY" else 1 - band)
        now = datetime.now(UTC)
        return Order(id=f"ORD-{uuid.uuid4().hex[:10].upper()}", strategy_id=strategy_id, symbol=symbol, side=side,
                     quantity=qty, filled_quantity=0, limit_price=q(limit, "0.01"), status="NEW", submitted_at=now,
                     updated_at=now, order_type="LMT", rebalance_run_id=rebalance_run_id,
                     compliance_status="PENDING" if self.compliance_gate else "CLEARED")

    # ---- rebalance runs (approved plans): SELLS, then BUYS once sells reach the fill-ratio threshold ------------
    async def _advance_rebalances(self, s: AsyncSession, prices: dict[str, float], now: datetime,
                                  corr: dict[str, str | None]) -> list[tuple[EventEnvelope, str]]:
        out: list[tuple[EventEnvelope, str]] = []
        runs = (await s.execute(select(RebalanceRun).where(RebalanceRun.status.in_(("REQUESTED", "SELLING", "BUYING")))
                                .with_for_update(skip_locked=True))).scalars().all()
        for run in runs:
            plan = await s.get(RebalancePlan, run.plan_id)
            if plan is None:
                continue
            before = run.status
            if run.status == "REQUESTED":
                sells = [t for t in plan.trades if t["side"] == "SELL"]
                out += await self._submit(s, run, sells, prices, corr)
                run.status, run.ticks_in_phase = ("SELLING" if sells else "BUYING"), 0
                if not sells:
                    out += await self._submit(s, run, [t for t in plan.trades if t["side"] == "BUY"], prices, corr)
            else:
                side = "SELL" if run.status == "SELLING" else "BUY"
                ratio, working = await self._fill_ratio(s, run.id, side)
                run.ticks_in_phase += 1
                if side == "SELL":
                    run.sell_fill_ratio = ratio
                else:
                    run.buy_fill_ratio = ratio
                if ratio >= FILL_RATIO_THRESHOLD:
                    if side == "SELL":
                        out += await self._submit(s, run, [t for t in plan.trades if t["side"] == "BUY"], prices, corr)
                        run.status, run.ticks_in_phase = "BUYING", 0
                    else:
                        run.status, run.completed_at = "COMPLETE", now
                        strat = await s.get(Strategy, run.strategy_id)
                        held = (await s.execute(select(Position.symbol).where(Position.strategy_id == run.strategy_id,
                                                                              Position.quantity > 0))).scalars().all()
                        if strat is not None:
                            strat.symbols = sorted(set(held))
                elif not working or run.ticks_in_phase > self.phase_timeout_ticks:
                    held = await self._held_symbols(s, run.id, side)
                    why = ("timed out" if working else "finished") + f" at a {side.lower()} fill ratio of {ratio:.2f} "
                    why += f"(< {FILL_RATIO_THRESHOLD})"
                    if held:
                        why += f"; compliance held: {', '.join(held)}"
                    why += "; buys were not sent" if side == "SELL" else "; the portfolio is partly rebalanced"
                    await self._cancel_working(s, run.id, now)
                    run.status, run.blocked_reason, run.completed_at = "BLOCKED", why, now
            run.updated_at = now
            if run.status != before:
                if run.status in ("COMPLETE", "BLOCKED"):
                    plan.status = run.status
                out.append((self._run_event(run), run.id))
        return out

    async def _submit(self, s: AsyncSession, run: RebalanceRun, trades: list[dict], prices: dict[str, float],
                      corr: dict[str, str | None]) -> list[tuple[EventEnvelope, str]]:
        out = []
        for t in trades:
            price = prices.get(t["symbol"]) or t["price"]
            order = self._order(run.strategy_id, t["symbol"], t["side"], int(t["quantity"]), price,
                                rebalance_run_id=run.id, band=0.003)
            s.add(order)
            await s.flush()
            out.append((self._event("OrderSubmitted", order, {t["symbol"]: run.correlation_id}), order.id))
        return out

    async def _fill_ratio(self, s: AsyncSession, run_id: str, side: str) -> tuple[float, bool]:
        rows = (await s.execute(select(Order).where(Order.rebalance_run_id == run_id, Order.side == side))).scalars().all()
        requested = sum(o.quantity for o in rows)
        filled = sum(o.filled_quantity for o in rows)
        working = any(o.status in OPEN_STATUSES for o in rows)
        return (filled / requested if requested else 1.0), working

    async def _held_symbols(self, s: AsyncSession, run_id: str, side: str) -> list[str]:
        rows = (await s.execute(select(Order.symbol).where(Order.rebalance_run_id == run_id, Order.side == side,
                                                           Order.compliance_status.in_(("HELD", "REJECTED"))))).scalars().all()
        return sorted(set(rows))

    async def _cancel_working(self, s: AsyncSession, run_id: str, now: datetime) -> None:
        for o in (await s.execute(select(Order).where(Order.rebalance_run_id == run_id,
                                                      Order.status.in_(OPEN_STATUSES)))).scalars().all():
            o.status, o.updated_at = "CANCELLED", now

    def _run_event(self, run: RebalanceRun) -> EventEnvelope:
        return make_event("RebalanceRunUpdated", PortfolioPayload(
            strategy_id=run.strategy_id, plan_id=run.plan_id, run_id=run.id, status=run.status,
            summary=run.blocked_reason or f"Rebalance run {run.status.lower()}",
            data={"sell_fill_ratio": run.sell_fill_ratio, "buy_fill_ratio": run.buy_fill_ratio}),
            source=SOURCE, correlation_id=run.correlation_id)

    def _event(self, event_type: str, order: Order, corr: dict[str, str | None]) -> EventEnvelope:
        fill = getattr(order, "_fill", None)
        payload = OrderEventPayload(
            order_id=order.id, strategy_id=order.strategy_id, symbol=order.symbol, side=order.side,  # type: ignore[arg-type]
            quantity=order.quantity, filled_quantity=order.filled_quantity,
            remaining_quantity=order.quantity - order.filled_quantity, limit_price=float(order.limit_price),
            status=order.status, fill_quantity=fill[0] if fill else None, fill_price=fill[1] if fill else None,
            reject_reason=order.reject_reason)
        correlation = corr.get(order.symbol) or self.gateway_corr or f"ord-{order.id}"
        return make_event(event_type, payload, source=SOURCE, correlation_id=correlation)
