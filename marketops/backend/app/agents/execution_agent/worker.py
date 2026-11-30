"""Execution Monitoring Agent worker.

- order-events: tracks rejections (a burst of rejections means a degraded gateway) and checks every fill for a
  discrepancy between the order's filled quantity and its recorded executions.
- every 5 s: scans working orders; one that has not completed within EXECUTION_DELAY_SECONDS (15 minutes in
  production; short for the demo) raises ORDER_EXECUTION_DELAYED, or PARTIAL_FILL_STALLED when partly filled.
  Many delayed orders at once also raise GATEWAY_DEGRADED.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from app.adk.offline_model import facts_block
from app.agents.common import AgentWorker
from app.agents.execution_agent import offline
from app.agents.execution_agent.tools import build_tools, publish_alert
from app.core.ids import new_id
from app.events import topics
from app.events.schemas import SEVERITY_RANK, EventEnvelope, OrderEventPayload, Severity
from app.models import Execution, ExecutionAlert, Order

log = logging.getLogger("marketops.execution_agent")
INSTRUCTION = ("The deterministic execution monitor detected a problem. Investigate with your tools and publish it "
               "(publish_execution_alert, once).")
REJECTION_WINDOW = 60.0
GATEWAY_REALERT_SECONDS = 300


def delay_severity(delay: float, threshold: float) -> Severity:
    if delay > 4 * threshold:
        return Severity.CRITICAL
    if delay > 2 * threshold:
        return Severity.HIGH
    return Severity.MEDIUM


class ExecutionAgentWorker(AgentWorker):
    agent_id = "execution_agent"
    package = "execution_agent"
    name = "Execution Monitoring Agent"
    description = "Tracks the simulated order lifecycle: delays, partial fills, rejections, gateway failures."
    topics = [topics.ORDER_EVENTS]
    offset_reset = "latest"

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.rejections: deque[tuple[float, str, str]] = deque()
        self.lock = asyncio.Lock()

    def tools(self) -> list[Any]:
        return build_tools(self.deps)

    def policy(self) -> Any:
        return offline.policy

    async def handle(self, event: EventEnvelope) -> None:
        o: OrderEventPayload = event.typed()
        now = event.timestamp.timestamp()
        if event.event_type == "OrderRejected":
            self.rejections.append((now, o.reject_reason or "UNKNOWN", event.correlation_id))
            while self.rejections and self.rejections[0][0] < now - REJECTION_WINDOW:
                self.rejections.popleft()
            count = len(self.rejections)
            if count >= 5:
                reasons: dict[str, int] = {}
                for _, r, _ in self.rejections:
                    reasons[r] = reasons.get(r, 0) + 1
                sev = Severity.CRITICAL if count >= 10 else Severity.HIGH
                await self._raise_gateway(sev, {"rejections_last_minute": count, "reject_reasons": reasons},
                                          f"{count} orders rejected in the last minute "
                                          f"({', '.join(f'{k}: {v}' for k, v in reasons.items())})", event.correlation_id,
                                          event)
        elif event.event_type in ("OrderFilled", "OrderPartiallyFilled"):
            async with self.sessions() as s:
                executed = (await s.execute(select(func.coalesce(func.sum(Execution.quantity), 0))
                                            .where(Execution.order_id == o.order_id))).scalar_one()
            if executed != o.filled_quantity and executed < o.filled_quantity:
                await self._create(
                    "EXECUTION_DISCREPANCY", Severity.HIGH, order=None, order_id=o.order_id, strategy_id=o.strategy_id,
                    symbol=o.symbol, metrics={"reported_filled": o.filled_quantity, "recorded_executions": int(executed),
                                              "requested_quantity": o.quantity},
                    description=f"Order {o.order_id} reports {o.filled_quantity} filled but executions total {executed}",
                    corr=event.correlation_id, trigger=event)

    async def background(self) -> None:
        while True:
            await asyncio.sleep(5)
            try:
                await self.scan()
            except Exception:  # noqa: BLE001
                log.exception("delay scan failed")

    async def scan(self) -> list[str]:
        threshold = float(self.settings.execution_delay_seconds)
        now = datetime.now(UTC)
        created: list[str] = []
        async with self.sessions() as s:
            working = (await s.execute(select(Order).where(Order.status.in_(("PENDING", "PARTIALLY_FILLED")))
                                       .order_by(Order.submitted_at))).scalars().all()
        delayed = []
        for o in working:
            since = o.last_fill_at if o.status == "PARTIALLY_FILLED" and o.last_fill_at else o.submitted_at
            delay = (now - since).total_seconds()
            if delay <= threshold:
                continue
            delayed.append(o)
            kind = "PARTIAL_FILL_STALLED" if o.status == "PARTIALLY_FILLED" else "ORDER_EXECUTION_DELAYED"
            sev = delay_severity(delay, threshold)
            async with self.sessions() as s:
                prev = (await s.execute(select(ExecutionAlert.severity).where(
                    ExecutionAlert.order_id == o.id, ExecutionAlert.alert_type == kind))).scalars().all()
            if prev and max(SEVERITY_RANK[Severity(p)] for p in prev) >= SEVERITY_RANK[sev]:
                continue
            remaining = o.quantity - o.filled_quantity
            alert = await self._create(
                kind, sev, order=o, order_id=o.id, strategy_id=o.strategy_id, symbol=o.symbol,
                metrics={"requested_quantity": o.quantity, "executed_quantity": o.filled_quantity,
                         "remaining_quantity": remaining, "delay_seconds": round(delay, 1),
                         "threshold_seconds": threshold, "status": o.status},
                description=(f"Order {o.id} ({o.side} {o.quantity} {o.symbol}, {o.strategy_id}) has been "
                             f"{'partially filled and stalled' if kind == 'PARTIAL_FILL_STALLED' else 'pending'} for "
                             f"{delay:.0f}s (threshold {threshold:.0f}s); {o.filled_quantity} executed, {remaining} remaining"),
                corr=f"exec-{o.id}", trigger=None)
            created.append(alert)
        if len(delayed) >= 5:
            await self._raise_gateway(Severity.CRITICAL if len(delayed) >= 10 else Severity.HIGH,
                                      {"delayed_orders": len(delayed),
                                       "strategies": sorted({o.strategy_id for o in delayed})},
                                      f"{len(delayed)} orders are stuck at the venue beyond {threshold:.0f}s",
                                      None, None)
        return created

    async def _raise_gateway(self, sev: Severity, metrics: dict[str, Any], description: str, corr: str | None,
                             trigger: EventEnvelope | None) -> None:
        async with self.lock:
            async with self.sessions() as s:
                recent = (await s.execute(select(ExecutionAlert).where(ExecutionAlert.alert_type == "GATEWAY_DEGRADED")
                                          .order_by(ExecutionAlert.created_at.desc()).limit(1))).scalar_one_or_none()
            if recent is not None and (datetime.now(UTC) - recent.created_at).total_seconds() < GATEWAY_REALERT_SECONDS \
                    and SEVERITY_RANK[Severity(recent.severity)] >= SEVERITY_RANK[sev]:
                return
            corr = corr or (recent.correlation_id if recent and (datetime.now(UTC) - recent.created_at).total_seconds()
                            < GATEWAY_REALERT_SECONDS else f"gateway-{datetime.now(UTC):%Y%m%d%H%M%S}")
            await self._create("GATEWAY_DEGRADED", sev, order=None, order_id=None, strategy_id=None, symbol=None,
                               metrics=metrics, description=f"Simulated trading gateway degraded: {description}",
                               corr=corr, trigger=trigger)

    async def _create(self, kind: str, sev: Severity, *, order: Order | None, order_id: str | None,
                      strategy_id: str | None, symbol: str | None, metrics: dict[str, Any], description: str,
                      corr: str, trigger: EventEnvelope | None) -> str:
        alert_id = new_id("EXA")
        async with self.sessions() as s, s.begin():
            s.add(ExecutionAlert(id=alert_id, alert_type=kind, severity=sev.value, order_id=order_id,
                                 strategy_id=strategy_id, symbol=symbol, metrics=metrics, description=description,
                                 status="ACTIVE", correlation_id=corr))
        facts = {"alert_id": alert_id, "alert_type": kind, "severity": sev.value, "order_id": order_id,
                 "strategy_id": strategy_id, "symbol": symbol, "description": description, **metrics, "simulated": True}
        try:
            outcome = await self.runtime.run(f"{INSTRUCTION}\n{facts_block(facts)}", purpose="assess_execution_issue",
                                             trigger_event_id=trigger.event_id if trigger else None, correlation_id=corr)
            async with self.sessions() as s, s.begin():
                row = await s.get(ExecutionAlert, alert_id)
                if row is not None:
                    row.adk_run_id = outcome.run.id
        except Exception:  # noqa: BLE001
            log.exception("execution assessment run failed; publishing the deterministic alert")
        finally:
            await publish_alert(self.deps, alert_id, None, "deterministic_fallback")
        return alert_id
