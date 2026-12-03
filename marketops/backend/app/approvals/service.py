"""Human approval decisions and their validation. Application-level business rules that sit on top of the ADK's native
interrupt: the ADK pauses the agent's run until someone answers; this service decides who may answer, records the
decision durably, and is what the Action Service checks before anything is executed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.events.schemas import ApprovalDecidedPayload, make_event
from app.models import Action, Approval, Incident, User
from app.producers.producer import Publisher
from app.services.audit import audit

#: Who may decide which kind of approval (separation of duties): trading actions and rebalances need a risk
#: manager / PM; releasing a compliance hold needs the compliance officer.
ROLE_LABELS = {"risk_manager": "a risk manager", "compliance_officer": "the compliance officer"}


class ApprovalError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


async def decide(sessions: async_sessionmaker[AsyncSession], publisher: Publisher, approval_id: str, *, approve: bool,
                 reviewer: str, note: str | None = None) -> Approval:
    failure: ApprovalError | None = None  # raised after commit, so its audit entry / EXPIRED status are kept
    async with sessions() as s, s.begin():
        user = (await s.execute(select(User).where(User.username == reviewer))).scalar_one_or_none()
        if user is None:
            raise ApprovalError("unknown_user", f"Unknown reviewer {reviewer!r}.", 401)
        target = await s.get(Approval, approval_id)
        required = target.required_role if target is not None else "risk_manager"
        if user.role != required:
            audit(s, actor=reviewer, actor_type="human", action="APPROVAL_DECISION_FORBIDDEN", entity_type="approval",
                  entity_id=approval_id, role=user.role, required_role=required)
            failure = ApprovalError("forbidden", f"{reviewer} ({user.role}) may not decide this approval: it needs "
                                                 f"{ROLE_LABELS.get(required, required)}.", 403)
    if failure:
        raise failure
    async with sessions() as s, s.begin():
        approval = (await s.execute(select(Approval).where(Approval.id == approval_id).with_for_update())).scalar_one_or_none()
        if approval is None:
            raise ApprovalError("not_found", "No such approval.", 404)
        if approval.status != "PENDING":
            raise ApprovalError("not_pending", f"This approval is {approval.status}, not PENDING.")
        now = datetime.now(UTC)
        if approval.expires_at and approval.expires_at < now:
            approval.status = "EXPIRED"
            audit(s, actor="system", actor_type="system", action="APPROVAL_EXPIRED", entity_type="approval",
                  entity_id=approval.id, correlation_id=approval.correlation_id)
            failure = ApprovalError("expired", "This approval request has expired.")
        else:
            approval.status = "APPROVED" if approve else "REJECTED"
            approval.reviewer, approval.decision_note, approval.decided_at = reviewer, note, now
            incident = await s.get(Incident, approval.incident_id, with_for_update=True) if approval.incident_id else None
            if incident is not None and not approve:
                incident.status = "OPEN"
                incident.updated_at = now
            audit(s, actor=reviewer, actor_type="human", action="APPROVAL_APPROVED" if approve else "APPROVAL_REJECTED",
                  entity_type="approval", entity_id=approval.id, correlation_id=approval.correlation_id,
                  incident_id=approval.incident_id, action_type=approval.action_type, target_id=approval.target_id,
                  note=note)
        snapshot = _copy(approval)
    if failure:
        raise failure
    event = make_event("ApprovalDecided", ApprovalDecidedPayload(
        approval_id=snapshot.id, kind=snapshot.kind, incident_id=snapshot.incident_id,
        decision=snapshot.status,  # type: ignore[arg-type]
        reviewer=reviewer, note=note), source="approval-service", correlation_id=snapshot.correlation_id)
    await publisher.publish(event, key=snapshot.incident_id or snapshot.subject_id or snapshot.id)
    return snapshot


def validate_for_execution(approval: Approval | None, action: Action) -> None:
    """Raises ApprovalError unless `approval` is a valid, human-made APPROVED decision for exactly this action."""
    if approval is None:
        raise ApprovalError("no_approval", "The action has no approval record.", 403)
    if approval.id != action.approval_id:
        raise ApprovalError("approval_mismatch", "The approval does not belong to this action.", 403)
    if approval.status != "APPROVED":
        raise ApprovalError("not_approved", f"Approval {approval.id} is {approval.status}.", 403)
    if not approval.reviewer or approval.decided_at is None:
        raise ApprovalError("no_reviewer", "An approval needs a recorded human reviewer and decision time.", 403)
    if approval.action_type != action.action_type or (approval.action_params or {}) != (action.params or {}):
        raise ApprovalError("scope_mismatch", "The action differs from what was approved.", 403)
    if approval.expires_at and approval.decided_at > approval.expires_at:
        raise ApprovalError("expired", "The approval was decided after it expired.", 403)


def _copy(row: Any) -> Any:
    """A detached snapshot of a row's column values, safe to use after the session closes."""
    clone = type(row)()
    for col in row.__table__.columns:
        setattr(clone, col.key, getattr(row, col.key))
    return clone
