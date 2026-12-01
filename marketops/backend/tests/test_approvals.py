"""Approval rules and the Action Service's validation: no sensitive action without a valid human approval."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.approvals.service import ApprovalError, decide
from app.models import Action, Approval, AuditLog, Incident, Strategy
from app.services.actions import create_for_approval, execute_action


async def make_approval(sessions, *, status="PENDING", action_type="PAUSE_STRATEGY", params=None, expires_in=60):
    async with sessions() as s, s.begin():
        s.add(Incident(id="INC-T1", title="t", severity="CRITICAL", status="AWAITING_APPROVAL", category="MARKET_RISK",
                       correlation_id="corr-t", affected_strategy_id="STRAT-MR-01", affected_symbols=["RELIANCE"],
                       findings=[]))
        await s.flush()  # no ORM relationships: insert the parent first
        s.add(Approval(id="APR-T1", incident_id="INC-T1", action_type=action_type,
                       action_params=params if params is not None else {"strategy_id": "STRAT-MR-01"},
                       target_id="STRAT-MR-01", requesting_agent="incident_coordinator", reason="test reason",
                       status=status, correlation_id="corr-t", dedupe_key="INC-T1:PAUSE:STRAT-MR-01",
                       expires_at=datetime.now(UTC) + timedelta(minutes=expires_in)))


async def strategy_status(sessions, sid="STRAT-MR-01"):
    async with sessions() as s:
        return (await s.get(Strategy, sid)).status


async def test_an_analyst_cannot_approve(db, publisher):
    await make_approval(db)
    with pytest.raises(ApprovalError) as e:
        await decide(db, publisher, "APR-T1", approve=True, reviewer="analyst")
    assert e.value.status == 403
    async with db() as s:
        assert (await s.get(Approval, "APR-T1")).status == "PENDING"
        assert (await s.execute(select(AuditLog).where(AuditLog.action == "APPROVAL_DECISION_FORBIDDEN"))).scalar_one()
    assert publisher.events == []


async def test_unknown_reviewer_and_double_decisions_are_refused(db, publisher):
    await make_approval(db)
    with pytest.raises(ApprovalError) as e:
        await decide(db, publisher, "APR-T1", approve=True, reviewer="nobody")
    assert e.value.status == 401
    await decide(db, publisher, "APR-T1", approve=True, reviewer="ops.lead")
    with pytest.raises(ApprovalError) as e:
        await decide(db, publisher, "APR-T1", approve=False, reviewer="risk.manager")
    assert e.value.code == "not_pending"
    assert [ev.payload["decision"] for ev in publisher.of_type("ApprovalDecided")] == ["APPROVED"]


async def test_an_expired_request_cannot_be_approved(db, publisher):
    await make_approval(db, expires_in=-1)
    with pytest.raises(ApprovalError) as e:
        await decide(db, publisher, "APR-T1", approve=True, reviewer="ops.lead")
    assert e.value.code == "expired"
    async with db() as s:
        assert (await s.get(Approval, "APR-T1")).status == "EXPIRED"


async def test_rejection_is_recorded_and_nothing_executes(db, publisher):
    await make_approval(db)
    ap = await decide(db, publisher, "APR-T1", approve=False, reviewer="ops.lead", note="not now")
    assert ap.status == "REJECTED" and ap.reviewer == "ops.lead"
    async with db() as s:
        assert (await s.get(Incident, "INC-T1")).status == "OPEN"
        assert (await s.execute(select(AuditLog).where(AuditLog.action == "APPROVAL_REJECTED"))).scalar_one()
    assert await strategy_status(db) == "ACTIVE"


async def test_approved_action_executes_once(db, publisher):
    await make_approval(db)
    await decide(db, publisher, "APR-T1", approve=True, reviewer="ops.lead")
    async with db() as s, s.begin():
        action, created = await create_for_approval(s, await s.get(Approval, "APR-T1"))
        again, created_again = await create_for_approval(s, await s.get(Approval, "APR-T1"))
    assert created and not created_again and again.id == action.id
    done = await execute_action(db, publisher, action.id, executor="test")
    assert done.status == "EXECUTED" and done.result["status_after"] == "PAUSED"
    assert await strategy_status(db) == "PAUSED"
    await execute_action(db, publisher, action.id, executor="test")  # duplicate request: idempotent
    assert len(publisher.of_type("ActionExecuted")) == 1


@pytest.mark.parametrize("status", ["PENDING", "REJECTED", "DRAFT"])
async def test_execution_without_an_approved_decision_is_blocked(db, publisher, status):
    await make_approval(db, status=status)
    async with db() as s, s.begin():
        s.add(Action(id="ACT-T1", approval_id="APR-T1", incident_id="INC-T1", action_type="PAUSE_STRATEGY",
                     params={"strategy_id": "STRAT-MR-01"}, correlation_id="corr-t"))
    with pytest.raises(ApprovalError) as e:
        await execute_action(db, publisher, "ACT-T1", executor="test")
    assert e.value.code == "not_approved"
    assert await strategy_status(db) == "ACTIVE"
    async with db() as s:
        assert (await s.get(Action, "ACT-T1")).status == "BLOCKED"


async def test_an_action_wider_than_its_approval_is_blocked(db, publisher):
    """Approved: pause STRAT-MR-01. Attempted: pause another strategy under the same approval."""
    await make_approval(db)
    await decide(db, publisher, "APR-T1", approve=True, reviewer="ops.lead")
    async with db() as s, s.begin():
        s.add(Action(id="ACT-T2", approval_id="APR-T1", incident_id="INC-T1", action_type="PAUSE_STRATEGY",
                     params={"strategy_id": "STRAT-BNK-03"}, correlation_id="corr-t"))
    with pytest.raises(ApprovalError) as e:
        await execute_action(db, publisher, "ACT-T2", executor="test")
    assert e.value.code == "scope_mismatch"
    assert await strategy_status(db, "STRAT-BNK-03") == "ACTIVE"
