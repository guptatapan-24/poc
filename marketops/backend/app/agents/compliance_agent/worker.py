"""Compliance Agent worker (Finflock Agentic Framework v1.1, section 6.5, figure 9: three checkpoints, one sign-off).

- StrategyActivationRequested (compliance-events) -> PRE_ACTIVATION: suitability, mode/registration, parameter bands.
- OrderSubmitted (order-events) -> PRE_RELEASE: the OMS only sends NEW orders that compliance CLEARED.
- OrderFilled / OrderPartiallyFilled -> POST_EXECUTION surveillance (limit respected, slippage): FLAGGED findings.
- ApprovalDecided (approval-events) -> the officer's sign-off resumes this agent's ADK run.

Outcome per checkpoint, decided by code (app/services/compliance_rules.py):
  PASSED   -> released at once
  REJECTED -> a HARD rule failed (pre-trade risk off, kill switch, LIVE without gate/registration): blocked, no sign-off
  HELD     -> a SOFT rule failed: held (the agent's one independent, protective action), then an ADK run drafts the
              decision note and asks the compliance officer, through the ADK's approval interrupt
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.adk.offline_model import facts_block
from app.agents.common import AgentWorker
from app.agents.compliance_agent import offline
from app.agents.compliance_agent.tools import block, build_tools, compliance_event, load_settings, release
from app.core.ids import stable_id
from app.events import topics
from app.events.schemas import EventEnvelope
from app.models import (Approval, ComplianceReview, Instrument, Order, Portfolio, Position, RestrictedSecurity,
                        Strategy)
from app.services.audit import audit
from app.services.compliance_rules import check_activation, check_execution, check_order, failed, outcome

log = logging.getLogger("marketops.compliance_agent")
INSTRUCTION = ("A compliance checkpoint failed and the subject is on hold. Draft the decision note and request the "
               "compliance officer's sign-off.")
FOLLOWUP = "The hold still has no sign-off request. Call propose_signoff, then request_compliance_signoff."

#: Deterministic suggested outcome per failed rule; the agent may suggest otherwise, the officer decides.
SUGGESTION = {"RESTRICTED_LIST": "REJECT", "ORDER_TYPE": "REJECT", "POSITION_LIMIT": "REJECT",
              "ORDER_RATE": "APPROVE_OVERRIDE", "SUITABILITY": "REJECT", "PARAM_EXPOSURE_BAND": "REQUEST_INFO",
              "PARAM_DRAWDOWN_BAND": "REQUEST_INFO", "PARAM_CONCENTRATION_BAND": "REQUEST_INFO"}


def suggest(failed_rules: list[str]) -> str:
    votes = [SUGGESTION.get(r, "REQUEST_INFO") for r in failed_rules]
    for choice in ("REJECT", "REQUEST_INFO", "APPROVE_OVERRIDE"):
        if choice in votes:
            return choice
    return "REQUEST_INFO"


class ComplianceAgentWorker(AgentWorker):
    agent_id = "compliance_agent"
    package = "compliance_agent"
    name = "Compliance Agent"
    description = ("Three checkpoints: before activation, before each order is released, after execution. Holds "
                   "what fails and drafts the decision note; the compliance officer signs off.")
    authority = "L1 advise · hold is L3 (protective)"
    topics = [topics.ORDER_EVENTS, topics.COMPLIANCE_EVENTS, topics.APPROVAL_EVENTS]

    def tools(self) -> list[Any]:
        return build_tools(self.deps)

    def policy(self) -> Any:
        return offline.policy

    async def handle(self, event: EventEnvelope) -> None:
        t = event.event_type
        if t == "OrderSubmitted":
            await self.pre_release(event)
        elif t in ("OrderFilled", "OrderPartiallyFilled"):
            await self.post_execution(event)
        elif t == "StrategyActivationRequested":
            await self.pre_activation(event)
        elif t == "ApprovalDecided":
            await self.on_decision(event)

    # ---- checkpoint 2: before each order intent is released ----------------------------------------------------
    async def pre_release(self, event: EventEnvelope) -> str | None:
        p = event.payload
        review_id = stable_id("CMP", "PRE_RELEASE", p["order_id"])
        out = None
        async with self.sessions() as s, s.begin():
            if await s.get(ComplianceReview, review_id) is not None:
                return None  # already reviewed (redelivery)
            order = (await s.execute(select(Order).where(Order.id == p["order_id"]).with_for_update())).scalar_one_or_none()
            if order is None or order.status != "NEW":
                return None
            settings = await load_settings(s)
            strat = await s.get(Strategy, order.strategy_id)
            inst = await s.get(Instrument, order.symbol)
            pos = (await s.execute(select(Position).where(Position.strategy_id == order.strategy_id,
                                                          Position.symbol == order.symbol))).scalar_one_or_none()
            restricted = await s.get(RestrictedSecurity, order.symbol)
            since = datetime.now(UTC) - timedelta(seconds=60)
            recent = (await s.execute(select(func.count()).where(Order.strategy_id == order.strategy_id,
                                                                 Order.submitted_at >= since))).scalar_one()
            halted = (await s.execute(select(func.count()).where(Strategy.status == "HALTED"))).scalar_one()
            results = check_order(symbol=order.symbol, side=order.side, quantity=order.quantity,
                                  price=float(order.limit_price), order_type=order.order_type,
                                  strategy_status=strat.status if strat else "UNKNOWN",
                                  position_qty=pos.quantity if pos else 0,
                                  position_limit_value=float(inst.position_limit_value) if inst else 0.0,
                                  restricted_reason=restricted.reason if restricted else None,
                                  orders_last_minute=int(recent), kill_switch_engaged=halted > 0, settings=settings)
            status = outcome(results)
            bad = failed(results)
            review = ComplianceReview(id=review_id, checkpoint="PRE_RELEASE", subject_type="ORDER", subject_id=order.id,
                                      strategy_id=order.strategy_id, symbol=order.symbol, status=status,
                                      rule_results=[r.as_dict() for r in results],
                                      suggested_outcome=suggest(bad) if bad else None,
                                      correlation_id=event.correlation_id)
            s.add(review)
            if status == "PASSED":
                order.compliance_status = "CLEARED"
                return review_id
            if status == "REJECTED":
                review.decided_at = datetime.now(UTC)
                summary = await block(s, review, bad[0])
                audit(s, actor=self.agent_id, actor_type="agent", action="COMPLIANCE_REJECTED", entity_type="order",
                      entity_id=order.id, correlation_id=event.correlation_id, rules=bad)
                out = compliance_event("ComplianceRejected", review, summary)
            else:
                order.compliance_status = "HELD"
                audit(s, actor=self.agent_id, actor_type="agent", action="COMPLIANCE_HOLD", entity_type="order",
                      entity_id=order.id, correlation_id=event.correlation_id, rules=bad)
                out = compliance_event("ComplianceHold", review, f"Order {order.id} ({order.side} {order.quantity} "
                                                                f"{order.symbol}) held: {', '.join(bad)}")
        await self.publisher.publish(out, key=out.payload["strategy_id"] or review_id)
        if status == "HELD":
            await self.seek_signoff(review_id)
        return review_id

    # ---- checkpoint 3: after execution -------------------------------------------------------------------------
    async def post_execution(self, event: EventEnvelope) -> str | None:
        p = event.payload
        if not p.get("fill_price"):
            return None
        async with self.sessions() as s, s.begin():
            settings = await load_settings(s)
            results = check_execution(side=p["side"], fill_price=float(p["fill_price"]),
                                      limit_price=float(p["limit_price"]), settings=settings)
            bad = failed(results)
            if not bad:
                return None
            review_id = stable_id("CMP", "POST_EXECUTION", event.event_id)
            if await s.get(ComplianceReview, review_id) is not None:
                return None
            # one review per fill: an order filled in parts has several (subject "<order>/<fill event>")
            review = ComplianceReview(id=review_id, checkpoint="POST_EXECUTION", subject_type="EXECUTION",
                                      subject_id=f"{p['order_id']}/{event.event_id[-8:]}", strategy_id=p["strategy_id"], symbol=p["symbol"],
                                      status="FLAGGED", rule_results=[r.as_dict() for r in results],
                                      decision_note={"facts": "; ".join(r.detail for r in results if not r.passed),
                                                     "rule_applied": ", ".join(bad), "suggested_outcome": "REVIEW",
                                                     "rationale": "Surveillance finding recorded for the record pack."},
                                      analysis_source="deterministic", correlation_id=event.correlation_id)
            s.add(review)
            audit(s, actor=self.agent_id, actor_type="agent", action="SURVEILLANCE_FLAG", entity_type="order",
                  entity_id=p["order_id"], correlation_id=event.correlation_id, rules=bad)
            out = compliance_event("ComplianceAlert", review, f"Fill of {p['order_id']} flagged: "
                                   + "; ".join(r.detail for r in results if not r.passed))
        await self.publisher.publish(out, key=p["strategy_id"])
        return review_id

    # ---- checkpoint 1: before a strategy is activated or edited ------------------------------------------------
    async def pre_activation(self, event: EventEnvelope) -> str | None:
        p = event.payload
        review_id = stable_id("CMP", "PRE_ACTIVATION", p["action_id"])
        action_to_run = None
        async with self.sessions() as s, s.begin():
            if await s.get(ComplianceReview, review_id) is not None:
                return None
            strat = await s.get(Strategy, p["strategy_id"])
            if strat is None:
                return None
            portfolio = await s.get(Portfolio, strat.portfolio_id)
            settings = await load_settings(s)
            params = p.get("params") or {}
            results = check_activation(
                strategy_id=strat.id, kind=strat.kind, capital=float(strat.capital),
                max_exposure=float(params.get("max_exposure", strat.max_exposure)),
                max_drawdown_pct=float(params.get("max_drawdown_pct", strat.max_drawdown_pct)),
                max_concentration_pct=float(params.get("max_concentration_pct", strat.max_concentration_pct)),
                mode=p.get("mode", "PAPER"), profile=portfolio.risk_profile if portfolio else "Moderate",
                settings=settings)
            status = outcome(results)
            bad = failed(results)
            review = ComplianceReview(id=review_id, checkpoint="PRE_ACTIVATION", subject_type="STRATEGY_ACTIVATION",
                                      subject_id=p["action_id"], strategy_id=strat.id, status=status,
                                      rule_results=[r.as_dict() for r in results],
                                      suggested_outcome=suggest(bad) if bad else None,
                                      correlation_id=event.correlation_id)
            s.add(review)
            if status == "PASSED":
                review.decided_at = datetime.now(UTC)
                summary, action_to_run = await release(s, review)
                out = compliance_event("ComplianceCleared", review, f"Activation of {strat.id} passed every "
                                                                    "pre-activation rule", action_id=action_to_run)
            elif status == "REJECTED":
                review.decided_at = datetime.now(UTC)
                summary = await block(s, review, bad[0])
                out = compliance_event("ComplianceRejected", review, f"{summary}: {', '.join(bad)}")
            else:
                out = compliance_event("ComplianceHold", review, f"Activation of {strat.id} held: {', '.join(bad)}")
            audit(s, actor=self.agent_id, actor_type="agent", action=f"COMPLIANCE_{status}", entity_type="strategy",
                  entity_id=strat.id, correlation_id=event.correlation_id, checkpoint="PRE_ACTIVATION", rules=bad,
                  requested_by=p.get("requested_by"))
        await self.publisher.publish(out, key=p["strategy_id"])
        if status == "HELD":
            await self.seek_signoff(review_id)
        return review_id

    # ---- the sign-off ------------------------------------------------------------------------------------------
    async def seek_signoff(self, review_id: str) -> bool:
        async with self.sessions() as s:
            r = await s.get(ComplianceReview, review_id)
        facts = {"review_id": r.id, "checkpoint": r.checkpoint, "subject_type": r.subject_type,
                 "subject_id": r.subject_id, "strategy_id": r.strategy_id, "symbol": r.symbol,
                 "failed_rules": [x for x in r.rule_results if not x["passed"]],
                 "suggested_outcome": r.suggested_outcome, "simulated": True}
        requested: list[str] = []
        try:
            run = await self.runtime.run(f"{INSTRUCTION}\n{facts_block(facts)}", purpose="draft_decision_note",
                                         correlation_id=r.correlation_id)
            requested = await self.register_approvals(run.run)
            if not requested and self.runtime.fallback is not None:  # the model did not ask: the policy does
                run = await self.runtime.run(f"{FOLLOWUP}\n{facts_block({**facts, 'followup': True})}",
                                             purpose="request_signoff_followup", correlation_id=r.correlation_id,
                                             use_fallback=True)
                requested = await self.register_approvals(run.run)
        except Exception:  # noqa: BLE001 - the subject stays held (fail closed)
            log.exception("sign-off request failed; %s stays on hold", review_id)
        async with self.sessions() as s, s.begin():
            row = await s.get(ComplianceReview, review_id)
            if row is not None and row.adk_run_id is None and requested:
                ap = await s.get(Approval, requested[0])
                row.adk_run_id = ap.adk_run_id if ap else None
        return bool(requested)

    async def after_decision(self, approval: Approval) -> None:
        """A rejected or expired sign-off: the review is REJECTED and its subject blocked (fail closed)."""
        if approval.kind != "COMPLIANCE_SIGNOFF" or approval.status not in ("REJECTED", "EXPIRED"):
            return
        async with self.sessions() as s, s.begin():
            r = await s.get(ComplianceReview, approval.subject_id, with_for_update=True)
            if r is None or r.status != "HELD":
                return
            r.status, r.officer, r.decided_at = "REJECTED", approval.reviewer, datetime.now(UTC)
            r.officer_reason = approval.decision_note or ("sign-off expired" if approval.status == "EXPIRED" else None)
            failed_rules = [x["rule"] for x in r.rule_results if not x["passed"]]
            summary = await block(s, r, failed_rules[0] if failed_rules else "REJECTED")
            audit(s, actor=approval.reviewer or "system", actor_type="human" if approval.status == "REJECTED" else "system",
                  action="COMPLIANCE_SIGNOFF_REJECTED", entity_type="compliance_review", entity_id=r.id,
                  correlation_id=r.correlation_id, reason=r.officer_reason)
            out = compliance_event("ComplianceRejected", r, summary)
        await self.publisher.publish(out, key=r.strategy_id or r.id)

