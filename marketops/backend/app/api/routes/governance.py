"""Compliance (policy, restricted list, reviews, record pack), strategy activation, and portfolio rebalancing APIs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.compliance_agent.tools import load_settings
from app.api.deps import db, require_role
from app.api.queries import strategies_with_risk
from app.api.serialize import row, rows
from app.core.ids import new_id
from app.events.schemas import PortfolioPayload, StrategyActivationRequestedPayload, make_event
from app.models import (Action, AgentExecution, Approval, AuditLog, ComplianceReview, ComplianceSetting, Incident,
                        Instrument, Order, Portfolio, RebalancePlan, RebalanceRun, RestrictedSecurity, Strategy, User)
from app.services.audit import audit

router = APIRouter(prefix="/api")
MODEL_PORTFOLIO = "STRAT-CORE-04"
COMPLIANCE_ONLY = require_role("compliance_officer")
PM_ONLY = require_role("risk_manager")


# ---- compliance --------------------------------------------------------------------------------------------------
@router.get("/compliance/overview")
async def compliance_overview(s: AsyncSession = Depends(db)) -> dict[str, Any]:
    settings = await load_settings(s)
    restricted = rows((await s.execute(select(RestrictedSecurity).order_by(RestrictedSecurity.symbol))).scalars().all())
    counts = [{"checkpoint": c, "status": st, "count": n} for c, st, n in (await s.execute(
        select(ComplianceReview.checkpoint, ComplianceReview.status, func.count())
        .group_by(ComplianceReview.checkpoint, ComplianceReview.status))).all()]
    portfolio = await s.get(Portfolio, "PF-001")
    return {"settings": settings, "restricted": restricted, "counts": counts,
            "client_profile": {"risk_profile": portfolio.risk_profile if portfolio else "Moderate",
                               "goal": portfolio.goal if portfolio else ""}}


class SettingsBody(BaseModel):
    pretrade_risk_enabled: bool | None = None
    live_trading_allowed: bool | None = None
    max_orders_per_minute: int | None = Field(None, ge=1, le=1000)
    allow_market_orders: bool | None = None
    surveillance_slippage_bps: float | None = Field(None, ge=1, le=1000)
    registered_algos: list[str] | None = None


@router.put("/compliance/settings")
async def update_settings(body: SettingsBody, request: Request, user: User = Depends(COMPLIANCE_ONLY)) -> dict[str, Any]:
    changes = body.model_dump(exclude_none=True)
    async with request.app.state.sessions() as s, s.begin():
        for key, value in changes.items():
            existing = await s.get(ComplianceSetting, key)
            if existing is None:
                s.add(ComplianceSetting(key=key, value=value, updated_by=user.username))
            else:
                existing.value, existing.updated_by, existing.updated_at = value, user.username, datetime.now(UTC)
        audit(s, actor=user.username, actor_type="human", action="COMPLIANCE_POLICY_CHANGED", entity_type="compliance",
              entity_id="settings", changes=changes)
        return await load_settings(s)


class ProfileBody(BaseModel):
    risk_profile: Literal["Conservative", "Moderate", "Aggressive"]


@router.put("/compliance/profile")
async def update_profile(body: ProfileBody, request: Request, user: User = Depends(COMPLIANCE_ONLY)) -> dict[str, Any]:
    async with request.app.state.sessions() as s, s.begin():
        p = await s.get(Portfolio, "PF-001", with_for_update=True)
        before, p.risk_profile = p.risk_profile, body.risk_profile
        audit(s, actor=user.username, actor_type="human", action="CLIENT_PROFILE_CHANGED", entity_type="portfolio",
              entity_id=p.id, before=before, after=body.risk_profile)
    return {"risk_profile": body.risk_profile}


class RestrictBody(BaseModel):
    symbol: str
    reason: str = Field(min_length=3, max_length=500)


@router.post("/compliance/restricted", status_code=201)
async def restrict(body: RestrictBody, request: Request, user: User = Depends(COMPLIANCE_ONLY)) -> dict[str, Any]:
    sym = body.symbol.upper()
    async with request.app.state.sessions() as s, s.begin():
        if await s.get(Instrument, sym) is None:
            raise HTTPException(422, {"error": "unknown_symbol"})
        existing = await s.get(RestrictedSecurity, sym)
        if existing is None:
            s.add(RestrictedSecurity(symbol=sym, reason=body.reason, added_by=user.username))
        audit(s, actor=user.username, actor_type="human", action="RESTRICTED_LIST_ADDED", entity_type="instrument",
              entity_id=sym, reason=body.reason)
    return {"symbol": sym, "reason": body.reason}


@router.delete("/compliance/restricted/{symbol}")
async def unrestrict(symbol: str, request: Request, user: User = Depends(COMPLIANCE_ONLY)) -> dict[str, Any]:
    async with request.app.state.sessions() as s, s.begin():
        r = await s.get(RestrictedSecurity, symbol.upper())
        if r is not None:
            await s.delete(r)
            audit(s, actor=user.username, actor_type="human", action="RESTRICTED_LIST_REMOVED", entity_type="instrument",
                  entity_id=symbol.upper())
    return {"removed": symbol.upper()}


@router.get("/compliance/reviews")
async def reviews(status: str | None = None, checkpoint: str | None = None, include_passed: bool = False,
                  limit: int = 100, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(ComplianceReview).order_by(ComplianceReview.created_at.desc()).limit(min(limit, 500))
    if status:
        q = q.where(ComplianceReview.status.in_(status.upper().split(",")))
    elif not include_passed:
        q = q.where(ComplianceReview.status != "PASSED")
    if checkpoint:
        q = q.where(ComplianceReview.checkpoint == checkpoint.upper())
    return rows((await s.execute(q)).scalars().all())


@router.get("/compliance/reviews/{review_id}")
async def review(review_id: str, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    r = await s.get(ComplianceReview, review_id)
    if r is None:
        raise HTTPException(404, {"error": "not_found"})
    ap = await s.get(Approval, r.approval_id) if r.approval_id else None
    return {**row(r), "approval": row(ap) if ap else None}


@router.get("/compliance/record-pack/{kind}/{subject_id}")
async def record_pack(kind: Literal["incident", "order", "strategy", "review", "plan"], subject_id: str,
                      s: AsyncSession = Depends(db)) -> Response:
    """Evidence, approvals and the AI-use log for one subject, as a JSON download (framework §6.5, after execution)."""
    subject: Any = None
    entity_ids = {subject_id}
    if kind == "incident":
        subject = await s.get(Incident, subject_id)
    elif kind == "order":
        subject = await s.get(Order, subject_id)
    elif kind == "strategy":
        subject = await s.get(Strategy, subject_id)
    elif kind == "review":
        subject = await s.get(ComplianceReview, subject_id)
    elif kind == "plan":
        subject = await s.get(RebalancePlan, subject_id)
    if subject is None:
        raise HTTPException(404, {"error": "not_found"})
    corr = getattr(subject, "correlation_id", None)
    reviews_q = select(ComplianceReview).where(or_(ComplianceReview.subject_id == subject_id,
                                                   ComplianceReview.subject_id.startswith(f"{subject_id}/"),
                                                   ComplianceReview.strategy_id == subject_id,
                                                   ComplianceReview.id == subject_id))
    found_reviews = (await s.execute(reviews_q.limit(200))).scalars().all()
    approvals = (await s.execute(select(Approval).where(or_(
        Approval.incident_id == subject_id, Approval.subject_id == subject_id, Approval.target_id == subject_id,
        Approval.subject_id.in_([r.id for r in found_reviews] or [""]))))).scalars().all()
    entity_ids |= {a.id for a in approvals} | {r.id for r in found_reviews}
    actions = (await s.execute(select(Action).where(Action.approval_id.in_([a.id for a in approvals] or [""])))).scalars().all()
    entity_ids |= {a.id for a in actions}
    corrs = {c for c in [corr, *(a.correlation_id for a in approvals), *(r.correlation_id for r in found_reviews)] if c}
    trail = (await s.execute(select(AuditLog).where(or_(AuditLog.entity_id.in_(entity_ids),
                                                        AuditLog.correlation_id.in_(corrs or {""})))
                             .order_by(AuditLog.ts))).scalars().all()
    ai_runs = (await s.execute(select(AgentExecution).where(AgentExecution.correlation_id.in_(corrs or {""}))
                               .order_by(AgentExecution.started_at))).scalars().all()
    pack = {
        "record_pack": {"kind": kind, "subject_id": subject_id, "generated_at": datetime.now(UTC).isoformat(),
                        "disclaimer": "SIMULATED paper-trading data. Generated by MarketOps for review; not legal advice."},
        "subject": row(subject),
        "compliance_reviews": rows(found_reviews),
        "approvals": rows(approvals),
        "actions": rows(actions),
        "audit_trail": rows(trail),
        "ai_use_log": [{"agent": e.agent_id, "purpose": e.purpose, "model": e.model, "status": e.status,
                        "adk_run_id": e.adk_run_id, "tokens_in": e.tokens_in, "tokens_out": e.tokens_out,
                        "tool_calls": e.tool_calls, "denied_calls": e.denied_calls, "started_at": row(e)["started_at"],
                        "output": e.output} for e in ai_runs],
    }
    return Response(json.dumps(pack, indent=2, default=str), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="record-pack-{kind}-{subject_id}.json"'})


# ---- strategy activation (compliance-gated) ----------------------------------------------------------------------
class ActivationBody(BaseModel):
    mode: Literal["PAPER", "LIVE"] = "PAPER"
    max_exposure: float | None = Field(None, gt=0)
    max_drawdown_pct: float | None = Field(None, gt=0, le=50)
    max_concentration_pct: float | None = Field(None, gt=0, le=100)


@router.post("/strategies/{strategy_id}/activate", status_code=202)
async def activate(strategy_id: str, request: Request, body: ActivationBody | None = None,
                   user: User = Depends(PM_ONLY)) -> dict[str, Any]:
    """A PM asks to (re)activate a strategy, optionally with new parameters. The request is the person's decision;
    the Compliance Agent's pre-activation checkpoint must clear it before the Action Service executes it."""
    body = body or ActivationBody()
    params: dict[str, Any] = {"strategy_id": strategy_id, "mode": body.mode,
                              **{k: v for k, v in body.model_dump(exclude={"mode"}).items() if v is not None}}
    async with request.app.state.sessions() as s, s.begin():
        strat = await s.get(Strategy, strategy_id)
        if strat is None:
            raise HTTPException(404, {"error": "not_found"})
        if strat.status == "ACTIVE" and len(params) == 2 and body.mode == strat.mode:
            raise HTTPException(409, {"error": "already_active", "detail": "Nothing to change."})
        now = datetime.now(UTC)
        corr = f"activate-{strategy_id.lower()}-{now:%H%M%S}"
        ap = Approval(id=new_id("APR"), kind="STRATEGY_ACTIVATION", subject_type="STRATEGY", subject_id=strategy_id,
                      required_role="risk_manager", action_type="ACTIVATE_STRATEGY", action_params=params,
                      target_id=strategy_id, requesting_agent=f"human:{user.username}",
                      reason=f"{user.username} requested activation of {strategy_id}", status="APPROVED",
                      reviewer=user.username, decided_at=now, correlation_id=corr,
                      dedupe_key=f"activate:{strategy_id}:{now.timestamp()}", details={"params": params})
        s.add(ap)
        await s.flush()
        action = Action(id=new_id("ACT"), approval_id=ap.id, action_type="ACTIVATE_STRATEGY", params=params,
                        status="AWAITING_COMPLIANCE", correlation_id=corr)
        s.add(action)
        audit(s, actor=user.username, actor_type="human", action="ACTIVATION_REQUESTED", entity_type="strategy",
              entity_id=strategy_id, correlation_id=corr, params=params)
    await request.app.state.producer.publish(make_event("StrategyActivationRequested", StrategyActivationRequestedPayload(
        strategy_id=strategy_id, approval_id=ap.id, action_id=action.id, requested_by=user.username, mode=body.mode,
        params={k: v for k, v in params.items() if isinstance(v, (int, float))}),
        source="dashboard", correlation_id=corr), key=strategy_id)
    return {"accepted": True, "action_id": action.id, "correlation_id": corr,
            "next": "the Compliance Agent checks suitability, mode and parameter bands"}


# ---- portfolio rebalancing ---------------------------------------------------------------------------------------
@router.get("/rebalancing/overview")
async def rebalancing_overview(s: AsyncSession = Depends(db)) -> dict[str, Any]:
    strategy = next((x for x in await strategies_with_risk(s) if x["id"] == MODEL_PORTFOLIO), None)
    plans = (await s.execute(select(RebalancePlan).where(RebalancePlan.strategy_id == MODEL_PORTFOLIO)
                             .order_by(RebalancePlan.created_at.desc()).limit(15))).scalars().all()
    runs = (await s.execute(select(RebalanceRun).where(RebalanceRun.strategy_id == MODEL_PORTFOLIO)
                            .order_by(RebalanceRun.started_at.desc()).limit(10))).scalars().all()
    latest = plans[0] if plans else None
    held = {p["symbol"] for p in strategy["positions"]} if strategy else set()
    approval = await s.get(Approval, latest.approval_id) if latest and latest.approval_id else None
    run_orders: dict[str, list[dict[str, Any]]] = {}
    if runs:
        for o in (await s.execute(select(Order).where(Order.rebalance_run_id.in_([r.id for r in runs])))).scalars().all():
            run_orders.setdefault(o.rebalance_run_id, []).append(
                {"id": o.id, "symbol": o.symbol, "side": o.side, "quantity": o.quantity, "filled": o.filled_quantity,
                 "status": o.status, "compliance": o.compliance_status, "reject_reason": o.reject_reason})
    capital = float(strategy["capital"]) if strategy else 0.0
    invested = sum(p["quantity"] * p["avg_price"] for p in strategy["positions"]) if strategy else 0.0
    return {
        "simulated": True, "strategy": strategy,
        "cash": round(capital + (strategy["realized_pnl"] if strategy else 0) - invested, 2),
        "holdings_viability": [v for v in (latest.viability if latest else []) if v["symbol"] in held],
        "universe_viability": latest.viability if latest else [],
        "latest_plan": row(latest) if latest else None,
        "latest_approval": row(approval) if approval else None,
        "plans": [{"id": p.id, "status": p.status, "trigger": p.trigger, "trades": len(p.trades),
                   "created_at": row(p)["created_at"], "analysis_source": p.analysis_source} for p in plans],
        "runs": [{**row(r), "orders": run_orders.get(r.id, [])} for r in runs],
    }


@router.get("/rebalancing/plans/{plan_id}")
async def plan(plan_id: str, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    p = await s.get(RebalancePlan, plan_id)
    if p is None:
        raise HTTPException(404, {"error": "not_found"})
    return row(p)


@router.post("/rebalancing/review", status_code=202)
async def request_review(request: Request, user: User = Depends(PM_ONLY)) -> dict[str, Any]:
    ev = make_event("RebalanceReviewRequested", PortfolioPayload(strategy_id=MODEL_PORTFOLIO, by=user.username,
                                                                 summary=f"review requested by {user.username}"),
                    source="dashboard", correlation_id=f"rebal-review-{datetime.now(UTC):%H%M%S}")
    await request.app.state.producer.publish(ev, key=MODEL_PORTFOLIO)
    return {"accepted": True, "correlation_id": ev.correlation_id}


class FlowBody(BaseModel):
    amount: float = Field(description="Positive for a deposit, negative for a withdrawal (INR, simulated).")
    note: str = Field("", max_length=300)


@router.post("/portfolio/flows", status_code=202)
async def cash_flow(body: FlowBody, request: Request, user: User = Depends(PM_ONLY)) -> dict[str, Any]:
    if body.amount == 0:
        raise HTTPException(422, {"error": "zero_amount"})
    async with request.app.state.sessions() as s, s.begin():
        strat = await s.get(Strategy, MODEL_PORTFOLIO, with_for_update=True)
        new_capital = float(strat.capital) + body.amount
        if new_capital <= 0:
            raise HTTPException(422, {"error": "insufficient_capital"})
        before, strat.capital = float(strat.capital), Decimal(str(round(new_capital, 2)))
        audit(s, actor=user.username, actor_type="human", action="CASH_FLOW_RECORDED", entity_type="strategy",
              entity_id=MODEL_PORTFOLIO, amount=body.amount, before=before, after=new_capital, note=body.note)
    ev = make_event("CashFlowRecorded", PortfolioPayload(strategy_id=MODEL_PORTFOLIO, amount=body.amount, by=user.username,
                                                         summary=body.note or ("deposit" if body.amount > 0 else "withdrawal")),
                    source="dashboard", correlation_id=f"flow-{datetime.now(UTC):%H%M%S}")
    await request.app.state.producer.publish(ev, key=MODEL_PORTFOLIO)
    return {"accepted": True, "capital_before": before, "capital_after": new_capital}

