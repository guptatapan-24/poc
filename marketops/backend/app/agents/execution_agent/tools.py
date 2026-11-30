"""Execution agent tools: orders:read, execution:read, execution:write (enforced by the ADK)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from adk import requires
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select

from app.agents.common import ToolDeps, dumps, restricted_tools
from app.events.schemas import ExecutionAlertPayload, Severity, make_event
from app.models import Execution, ExecutionAlert, Order
from app.services.audit import audit


class ExecutionAssessment(BaseModel):
    alert_id: str
    assessment: str = Field(min_length=20, max_length=2000)


async def execution_stats(deps: ToolDeps, minutes: int = 5) -> dict:
    since = datetime.now(UTC) - timedelta(minutes=max(1, min(60, minutes)))
    async with deps.sessions() as s:
        by_status = dict((await s.execute(select(Order.status, func.count()).where(Order.updated_at >= since)
                                          .group_by(Order.status))).all())
        reasons = dict((await s.execute(select(Order.reject_reason, func.count()).where(
            Order.updated_at >= since, Order.status == "REJECTED").group_by(Order.reject_reason))).all())
        working = (await s.execute(select(func.count()).where(Order.status.in_(("NEW", "PENDING", "PARTIALLY_FILLED"))))).scalar_one()
        oldest = (await s.execute(select(func.min(Order.submitted_at)).where(
            Order.status.in_(("PENDING", "PARTIALLY_FILLED"))))).scalar_one()
        fills = (await s.execute(select(func.count()).where(Execution.executed_at >= since))).scalar_one()
    terminal = sum(v for k, v in by_status.items() if k in ("FILLED", "REJECTED", "CANCELLED"))
    return {"window_minutes": minutes, "orders_by_status": by_status, "reject_reasons": reasons,
            "rejection_rate_percent": round(by_status.get("REJECTED", 0) / terminal * 100, 1) if terminal else 0.0,
            "working_orders": working, "fills": fills,
            "oldest_working_age_seconds": (datetime.now(UTC) - oldest).total_seconds() if oldest else None,
            "simulated": True}


def execution_event(row: ExecutionAlert, a: ExecutionAssessment | None, source: str):
    m = row.metrics or {}
    payload = ExecutionAlertPayload(
        alert_id=row.id, alert_type=row.alert_type, severity=Severity(row.severity), order_id=row.order_id,  # type: ignore[arg-type]
        strategy_id=row.strategy_id, symbol=row.symbol, requested_quantity=m.get("requested_quantity"),
        executed_quantity=m.get("executed_quantity"), remaining_quantity=m.get("remaining_quantity"),
        delay_seconds=m.get("delay_seconds"), metrics=m, description=row.description,
        assessment=a.assessment if a else None, analysis_source=source)
    event_type = "OrderExecutionDelayed" if row.alert_type == "ORDER_EXECUTION_DELAYED" else "ExecutionAlert"
    return make_event(event_type, payload, source="execution_agent", correlation_id=row.correlation_id)


async def publish_alert(deps: ToolDeps, alert_id: str, a: ExecutionAssessment | None, source: str) -> str:
    async with deps.sessions() as s, s.begin():
        row = (await s.execute(select(ExecutionAlert).where(ExecutionAlert.id == alert_id).with_for_update())).scalar_one_or_none()
        if row is None:
            return dumps({"error": f"unknown alert_id {alert_id}"})
        if row.published:
            return dumps({"status": "already_published", "alert_id": alert_id})
        if a is not None:
            row.assessment = a.model_dump()
        row.analysis_source, row.published = source, True
        event = execution_event(row, a, source)
        audit(s, actor="execution_agent", actor_type="agent", action="EXECUTION_ALERT_PUBLISHED",
              entity_type="execution_alert", entity_id=row.id, correlation_id=row.correlation_id,
              alert_type=row.alert_type, severity=row.severity, order_id=row.order_id)
        await deps.publisher.publish(event, key=row.strategy_id or row.order_id or row.id)
    return dumps({"status": "published", "alert_id": alert_id, "event_id": event.event_id})


def build_tools(deps: ToolDeps) -> list:
    @requires("orders:read")
    async def get_order_details(order_id: str) -> str:
        """An order's state and its fills."""
        async with deps.sessions() as s:
            o = await s.get(Order, order_id)
            if o is None:
                return dumps({"error": f"unknown order {order_id}"})
            fills = (await s.execute(select(Execution).where(Execution.order_id == order_id))).scalars().all()
        now = datetime.now(UTC)
        return dumps({"order_id": o.id, "strategy_id": o.strategy_id, "symbol": o.symbol, "side": o.side,
                      "quantity": o.quantity, "filled_quantity": o.filled_quantity, "status": o.status,
                      "limit_price": float(o.limit_price), "reject_reason": o.reject_reason,
                      "age_seconds": round((now - o.submitted_at).total_seconds(), 1),
                      "fills": [{"quantity": f.quantity, "price": float(f.price), "at": f.executed_at} for f in fills],
                      "simulated": True})

    @requires("execution:read")
    async def get_execution_stats(minutes: int = 5) -> str:
        """Order outcomes, rejection reasons and rate, working orders and fills over the last N minutes."""
        return dumps(await execution_stats(deps, minutes))

    @requires("execution:write")
    async def publish_execution_alert(alert_id: str, assessment: str) -> str:
        """Publish the execution alert for a detected problem, with your assessment. Call once."""
        try:
            a = ExecutionAssessment(alert_id=alert_id, assessment=assessment)
        except ValidationError as e:
            return dumps({"error": "invalid assessment", "details": e.errors(include_url=False)[:3]})
        return await publish_alert(deps, alert_id, a, deps.analysis_source)

    return [get_order_details, get_execution_stats, publish_execution_alert, *restricted_tools(deps)]
