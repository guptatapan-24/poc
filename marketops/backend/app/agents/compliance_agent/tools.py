"""Compliance Agent tools, and the compliance store shared with the API and the Action Service."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from adk import requires
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.common import ToolDeps, dumps, restricted_tools
from app.core.ids import new_id
from app.database.seed import COMPLIANCE_DEFAULTS
from app.events.schemas import CompliancePayload, make_event
from app.models import Action, Approval, ComplianceReview, ComplianceSetting, Order, Position, Strategy
from app.services.audit import audit


async def load_settings(s: AsyncSession) -> dict[str, Any]:
    rows = (await s.execute(select(ComplianceSetting))).scalars().all()
    return {**COMPLIANCE_DEFAULTS, **{r.key: r.value for r in rows}}


def compliance_event(event_type: str, review: ComplianceReview, summary: str, *, action_id: str | None = None):
    return make_event(event_type, CompliancePayload(
        review_id=review.id, checkpoint=review.checkpoint, subject_type=review.subject_type,  # type: ignore[arg-type]
        subject_id=review.subject_id, strategy_id=review.strategy_id, symbol=review.symbol, status=review.status,
        failed_rules=[r["rule"] for r in review.rule_results if not r["passed"]], summary=summary,
        approval_id=review.approval_id, action_id=action_id), source="compliance_agent",
        correlation_id=review.correlation_id)


async def release(s: AsyncSession, review: ComplianceReview) -> tuple[str, str | None]:
    """Apply a cleared or overridden review to its subject. Returns (summary, action id to execute or None)."""
    if review.subject_type == "ORDER":
        order = await s.get(Order, review.subject_id, with_for_update=True)
        if order is not None and order.status == "NEW" and order.compliance_status in ("PENDING", "HELD"):
            order.compliance_status = "CLEARED"
            return f"Order {order.id} released to the venue", None
        return f"Order {review.subject_id} no longer waiting; nothing released", None
    return f"Activation {review.subject_id} cleared for execution", review.subject_id  # subject is the action id


async def block(s: AsyncSession, review: ComplianceReview, reason: str) -> str:
    """Apply a rejected review to its subject: the order is rejected, the activation blocked. Fail closed."""
    if review.subject_type == "ORDER":
        order = await s.get(Order, review.subject_id, with_for_update=True)
        if order is not None and order.status == "NEW":
            order.status, order.compliance_status = "REJECTED", "REJECTED"
            order.reject_reason, order.updated_at = f"COMPLIANCE:{reason}"[:128], datetime.now(UTC)
        return f"Order {review.subject_id} rejected by compliance"
    action = await s.get(Action, review.subject_id, with_for_update=True)
    if action is not None and action.status in ("AWAITING_COMPLIANCE", "APPROVED"):
        action.status, action.result = "BLOCKED", {"blocked": "compliance", "reason": reason}
    return f"Activation {review.subject_id} blocked by compliance"


class DecisionNote(BaseModel):
    review_id: str
    facts: str = Field(min_length=10, max_length=3000)
    rule_applied: str = Field(min_length=3, max_length=1000)
    suggested_outcome: Literal["APPROVE_OVERRIDE", "REJECT", "REQUEST_INFO"]
    rationale: str = Field(min_length=10, max_length=2000)

    @field_validator("suggested_outcome", mode="before")
    @classmethod
    def _canonical(cls, v: object) -> object:
        return v.strip().upper().replace(" ", "_") if isinstance(v, str) else v


def build_tools(deps: ToolDeps) -> list:
    @requires("compliance:read")
    async def get_compliance_review(review_id: str) -> str:
        """The compliance review: checkpoint, subject, every rule with its result, detail and basis."""
        async with deps.sessions() as s:
            r = await s.get(ComplianceReview, review_id)
        if r is None:
            return dumps({"error": f"unknown review {review_id}"})
        return dumps({"review_id": r.id, "checkpoint": r.checkpoint, "subject_type": r.subject_type,
                      "subject_id": r.subject_id, "strategy_id": r.strategy_id, "symbol": r.symbol,
                      "status": r.status, "rules": r.rule_results, "suggested_outcome": r.suggested_outcome})

    @requires("orders:read", "portfolio:read")
    async def get_subject_context(review_id: str) -> str:
        """Context of the reviewed subject: the order and its strategy's position, or the activation request."""
        async with deps.sessions() as s:
            r = await s.get(ComplianceReview, review_id)
            if r is None:
                return dumps({"error": f"unknown review {review_id}"})
            strat = await s.get(Strategy, r.strategy_id) if r.strategy_id else None
            out: dict[str, Any] = {"strategy": {"id": strat.id, "name": strat.name, "kind": strat.kind,
                                                "status": strat.status, "mode": strat.mode,
                                                "capital": float(strat.capital),
                                                "max_exposure": float(strat.max_exposure)} if strat else None}
            if r.subject_type == "ORDER":
                o = await s.get(Order, r.subject_id)
                pos = (await s.execute(select(Position).where(Position.strategy_id == r.strategy_id,
                                                              Position.symbol == r.symbol))).scalar_one_or_none()
                out["order"] = {"id": o.id, "symbol": o.symbol, "side": o.side, "quantity": o.quantity,
                                "limit_price": float(o.limit_price), "order_type": o.order_type,
                                "status": o.status} if o else None
                out["position_quantity"] = pos.quantity if pos else 0
            else:
                a = await s.get(Action, r.subject_id)
                out["activation_request"] = {"action_id": a.id, "params": a.params} if a else None
        out["simulated"] = True
        return dumps(out)

    @requires("compliance:write")
    async def draft_decision_note(review_id: str, facts: str, rule_applied: str, suggested_outcome: str,
                                  rationale: str) -> str:
        """Store the drafted decision note for the compliance officer (suggested_outcome: APPROVE_OVERRIDE, REJECT or
        REQUEST_INFO)."""
        try:
            note = DecisionNote(review_id=review_id, facts=facts, rule_applied=rule_applied,
                                suggested_outcome=suggested_outcome, rationale=rationale)  # type: ignore[arg-type]
        except ValidationError as e:
            return dumps({"error": "invalid note", "details": e.errors(include_url=False)[:3]})
        async with deps.sessions() as s, s.begin():
            r = await s.get(ComplianceReview, review_id, with_for_update=True)
            if r is None:
                return dumps({"error": f"unknown review {review_id}"})
            r.decision_note = {**note.model_dump(), "drafted_at": datetime.now(UTC).isoformat()}
            r.analysis_source = deps.analysis_source
            audit(s, actor="compliance_agent", actor_type="agent", action="DECISION_NOTE_DRAFTED",
                  entity_type="compliance_review", entity_id=r.id, correlation_id=r.correlation_id,
                  suggested_outcome=note.suggested_outcome, analysis_source=deps.analysis_source)
        return dumps({"status": "stored", "review_id": review_id})

    @requires("approval:request")
    async def propose_signoff(review_id: str) -> str:
        """Prepare the compliance officer's sign-off for a held review. Returns a proposal_id for
        request_compliance_signoff."""
        async with deps.sessions() as s, s.begin():
            r = await s.get(ComplianceReview, review_id, with_for_update=True)
            if r is None or r.status != "HELD":
                return dumps({"error": "the review is unknown or not on hold"})
            key = f"signoff:{r.id}"
            existing = (await s.execute(select(Approval).where(Approval.dedupe_key == key))).scalar_one_or_none()
            if existing is not None:
                if existing.status == "DRAFT":
                    return dumps({"proposal_id": existing.id, "status": "DRAFT"})
                return dumps({"error": f"sign-off already requested ({existing.status})", "proposal_id": existing.id})
            failed = [x for x in r.rule_results if not x["passed"]]
            note = r.decision_note or {}
            ap = Approval(id=new_id("APR"), kind="COMPLIANCE_SIGNOFF", subject_type="COMPLIANCE_REVIEW",
                          subject_id=r.id, required_role="compliance_officer", action_type="COMPLIANCE_RELEASE",
                          action_params={"review_id": r.id}, target_id=r.subject_id,
                          requesting_agent="compliance_agent",
                          reason=note.get("rationale") or "; ".join(x["detail"] for x in failed),
                          risk_assessment="; ".join(f"{x['rule']}: {x['detail']} ({x['basis']})" for x in failed),
                          details={"checkpoint": r.checkpoint, "subject_type": r.subject_type,
                                   "subject_id": r.subject_id, "strategy_id": r.strategy_id, "symbol": r.symbol,
                                   "failed_rules": failed, "decision_note": note,
                                   "suggested_outcome": note.get("suggested_outcome") or r.suggested_outcome},
                          status="DRAFT", correlation_id=r.correlation_id, dedupe_key=key)
            s.add(ap)
            r.approval_id = ap.id
        return dumps({"proposal_id": ap.id, "status": "DRAFT", "next": "call request_compliance_signoff"})

    @requires("approval:request")
    async def request_compliance_signoff(proposal_id: str) -> str:
        """Ask the compliance officer to sign off a held review. The run pauses until the officer decides. Runs only
        on approval: the hold is then released, with the officer's reason recorded."""
        async with deps.sessions() as s, s.begin():
            ap = (await s.execute(select(Approval).where(Approval.id == proposal_id).with_for_update())).scalar_one_or_none()
            if ap is None or ap.kind != "COMPLIANCE_SIGNOFF":
                return dumps({"error": f"unknown sign-off {proposal_id}"})
            if ap.status != "APPROVED":
                return dumps({"status": ap.status, "error": "no recorded sign-off; the hold stays"})
            r = await s.get(ComplianceReview, ap.subject_id, with_for_update=True)
            if r is None or r.status != "HELD":
                return dumps({"status": r.status if r else "unknown", "note": "nothing to release"})
            r.status, r.officer, r.officer_reason, r.decided_at = "OVERRIDDEN", ap.reviewer, ap.decision_note, datetime.now(UTC)
            summary, action_id = await release(s, r)
            audit(s, actor=ap.reviewer or "compliance_officer", actor_type="human", action="COMPLIANCE_OVERRIDE",
                  entity_type="compliance_review", entity_id=r.id, correlation_id=r.correlation_id,
                  reason=ap.decision_note, subject_type=r.subject_type, subject_id=r.subject_id)
            await deps.publisher.publish(compliance_event("ComplianceCleared", r, f"Signed off by {ap.reviewer}: {summary}",
                                                          action_id=action_id), key=r.strategy_id or r.id)
        return dumps({"status": "released", "review_id": r.id, "signed_off_by": ap.reviewer, "summary": summary})

    return [get_compliance_review, get_subject_context, draft_decision_note, propose_signoff,
            request_compliance_signoff, *restricted_tools(deps)]
