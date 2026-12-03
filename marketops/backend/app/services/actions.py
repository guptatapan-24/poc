"""The Action Service: the only code that changes trading state (simulated), and only for a validated human approval.

Sensitive operations: PAUSE_STRATEGY, CANCEL_ORDER, MODIFY_EXPOSURE_LIMIT, EMERGENCY_STOP. Execution is idempotent:
one action per approval (unique constraint), and an EXECUTED action is never executed again.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.approvals.service import ApprovalError, _copy, validate_for_execution
from app.core.ids import new_id
from app.core.logging import log_fields
from app.events.schemas import ActionPayload, ActionType, make_event
from app.models import Action, Approval, ComplianceReview, Order, RebalancePlan, RebalanceRun, Strategy
from app.producers.producer import Publisher
from app.services.audit import audit

log = logging.getLogger("marketops.actions")
OPEN_ORDER_STATUSES = ("NEW", "PENDING", "PARTIALLY_FILLED")


class ActionError(Exception):
    pass


def action_event(event_type: str, action: Action, *, error: str | None = None, source: str = "action-service") -> Any:
    return make_event(event_type, ActionPayload(action_id=action.id, approval_id=action.approval_id,
                                                incident_id=action.incident_id, action_type=ActionType(action.action_type),
                                                params=action.params or {}, status=action.status, result=action.result,
                                                error=error),
                      source=source, correlation_id=action.correlation_id)


async def create_for_approval(s: AsyncSession, approval: Approval) -> tuple[Action, bool]:
    """The action an APPROVED approval authorises. Idempotent: (action, created)."""
    existing = (await s.execute(select(Action).where(Action.approval_id == approval.id))).scalar_one_or_none()
    if existing is not None:
        return existing, False
    action = Action(id=new_id("ACT"), approval_id=approval.id, incident_id=approval.incident_id,
                    action_type=approval.action_type, params=dict(approval.action_params or {}), status="APPROVED",
                    correlation_id=approval.correlation_id)
    s.add(action)
    await s.flush()
    return action, True


async def _perform(s: AsyncSession, action: Action) -> dict[str, Any]:
    p = action.params or {}
    now = datetime.now(UTC)
    match ActionType(action.action_type):
        case ActionType.PAUSE_STRATEGY:
            strat = await s.get(Strategy, p.get("strategy_id"), with_for_update=True)
            if strat is None:
                raise ActionError(f"unknown strategy {p.get('strategy_id')}")
            before = strat.status
            if strat.status == "ACTIVE":
                strat.status, strat.updated_at = "PAUSED", now
            return {"strategy_id": strat.id, "status_before": before, "status_after": strat.status}
        case ActionType.CANCEL_ORDER:
            order = await s.get(Order, p.get("order_id"), with_for_update=True)
            if order is None:
                raise ActionError(f"unknown order {p.get('order_id')}")
            before = order.status
            if order.status in OPEN_ORDER_STATUSES:
                order.status, order.updated_at = "CANCELLED", now
            return {"order_id": order.id, "status_before": before, "status_after": order.status,
                    "filled_quantity": order.filled_quantity, "cancelled_quantity": order.quantity - order.filled_quantity
                    if order.status == "CANCELLED" else 0}
        case ActionType.MODIFY_EXPOSURE_LIMIT:
            strat = await s.get(Strategy, p.get("strategy_id"), with_for_update=True)
            if strat is None:
                raise ActionError(f"unknown strategy {p.get('strategy_id')}")
            new_limit = Decimal(str(p.get("new_limit")))
            if new_limit <= 0 or new_limit > strat.capital * 2:
                raise ActionError("the new limit must be positive and at most twice the strategy's capital")
            before = float(strat.max_exposure)
            strat.max_exposure, strat.updated_at = new_limit, now
            return {"strategy_id": strat.id, "limit_before": before, "limit_after": float(new_limit)}
        case ActionType.ACTIVATE_STRATEGY:
            strat = await s.get(Strategy, p.get("strategy_id"), with_for_update=True)
            if strat is None:
                raise ActionError(f"unknown strategy {p.get('strategy_id')}")
            before = {"status": strat.status, "mode": strat.mode, "max_exposure": float(strat.max_exposure),
                      "max_drawdown_pct": strat.max_drawdown_pct, "max_concentration_pct": strat.max_concentration_pct}
            if p.get("max_exposure") is not None:
                strat.max_exposure = Decimal(str(p["max_exposure"]))
            if p.get("max_drawdown_pct") is not None:
                strat.max_drawdown_pct = float(p["max_drawdown_pct"])
            if p.get("max_concentration_pct") is not None:
                strat.max_concentration_pct = float(p["max_concentration_pct"])
            strat.mode = p.get("mode") or strat.mode
            strat.status, strat.updated_at = "ACTIVE", now
            return {"strategy_id": strat.id, "before": before, "status_after": "ACTIVE", "mode": strat.mode}
        case ActionType.REBALANCE_PORTFOLIO:
            plan = await s.get(RebalancePlan, p.get("plan_id"), with_for_update=True)
            if plan is None or plan.status != "APPROVED":
                raise ActionError(f"plan {p.get('plan_id')} is not an approved plan")
            existing = (await s.execute(select(RebalanceRun).where(RebalanceRun.plan_id == plan.id))).scalar_one_or_none()
            if existing is None:
                existing = RebalanceRun(id=new_id("RBR"), plan_id=plan.id, strategy_id=plan.strategy_id,
                                        action_id=action.id, status="REQUESTED", correlation_id=plan.correlation_id)
                s.add(existing)
            plan.status = "EXECUTING"
            return {"plan_id": plan.id, "run_id": existing.id, "status": "REQUESTED",
                    "trades": len(plan.trades), "phases": "SELLS then BUYS (fill ratio >= 0.95)"}
        case ActionType.EMERGENCY_STOP:
            halted = (await s.execute(update(Strategy).where(Strategy.status != "HALTED").values(
                status="HALTED", updated_at=now).returning(Strategy.id))).scalars().all()
            cancelled = (await s.execute(update(Order).where(Order.status.in_(OPEN_ORDER_STATUSES)).values(
                status="CANCELLED", updated_at=now).returning(Order.id))).scalars().all()
            return {"halted_strategies": list(halted), "cancelled_orders": len(cancelled)}
    raise ActionError(f"unsupported action {action.action_type}")


async def execute_action(sessions: async_sessionmaker[AsyncSession], publisher: Publisher, action_id: str, *,
                         executor: str) -> Action:
    """Validate the approval, then execute. Raises ApprovalError (blocked) or returns the action (EXECUTED/FAILED)."""
    event_type, error = "ActionExecuted", None
    async with sessions() as s, s.begin():
        action = (await s.execute(select(Action).where(Action.id == action_id).with_for_update())).scalar_one_or_none()
        if action is None:
            raise ApprovalError("not_found", "No such action.", 404)
        if action.status == "EXECUTED":
            return _copy(action)  # idempotent: a duplicate request changes nothing
        approval = await s.get(Approval, action.approval_id)
        blocked: ApprovalError | None = None
        try:
            validate_for_execution(approval, action)
        except ApprovalError as e:
            blocked = e
            action.status = "BLOCKED"
            action.result = {"blocked": e.code, "reason": e.message}
            audit(s, actor=executor, actor_type="service", action="ACTION_BLOCKED", entity_type="action",
                  entity_id=action.id, correlation_id=action.correlation_id, reason=e.message)
    if blocked is not None:  # the BLOCKED record is committed; nothing was executed
        raise blocked
    async with sessions() as s, s.begin():
        action = (await s.execute(select(Action).where(Action.id == action_id).with_for_update())).scalar_one()
        if action.status == "EXECUTED":
            return _copy(action)
        approval = await s.get(Approval, action.approval_id)
        validate_for_execution(approval, action)
        if action.action_type == ActionType.ACTIVATE_STRATEGY:  # a person asked; compliance must have cleared it
            review = (await s.execute(select(ComplianceReview).where(
                ComplianceReview.checkpoint == "PRE_ACTIVATION", ComplianceReview.subject_id == action.id))).scalar_one_or_none()
            if review is None or review.status not in ("PASSED", "OVERRIDDEN"):
                raise ApprovalError("compliance_not_cleared", "Compliance has not cleared this activation.", 403)
        try:
            async with s.begin_nested():
                result = await _perform(s, action)
            action.status, action.result = "EXECUTED", result
        except ActionError as e:
            action.status, action.result, error, event_type = "FAILED", {"error": str(e)}, str(e), "ActionFailed"
        action.executed_by, action.executed_at = executor, datetime.now(UTC)
        audit(s, actor=executor, actor_type="service", action=f"ACTION_{action.status}", entity_type="action",
              entity_id=action.id, correlation_id=action.correlation_id, action_type=action.action_type,
              approval_id=action.approval_id, reviewer=approval.reviewer if approval else None, result=action.result)
        snapshot = _copy(action)
    log_fields(log, logging.INFO, "action executed", action_id=snapshot.id, status=snapshot.status,
               action_type=snapshot.action_type)
    await publisher.publish(action_event(event_type, snapshot, error=error), key=snapshot.incident_id)
    return snapshot
