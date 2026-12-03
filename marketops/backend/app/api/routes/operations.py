"""Agents, incidents, approvals, actions, events, audit and the reliability-demo controls."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user, db, require_role
from app.api.routes.trading import agent_health
from app.api.serialize import row, rows
from app.approvals.service import ApprovalError, decide
from app.events.schemas import AgentCommand, EventEnvelope, make_event
from app.events.topics import ALL_TOPICS
from app.models import (Action, AgentExecution, AgentRecord, Approval, AuditLog, DeadLetter, EventProcessing, EventRecord,
                        FaultInjection, Incident, IncidentAlert, User)
from app.services.actions import execute_action
from app.services.audit import audit

router = APIRouter(prefix="/api")
WORKER_IDS = {"market_agent", "risk_agent", "execution_agent", "incident_coordinator", "compliance_agent",
              "rebalancer_agent"}


def approval_http(e: ApprovalError) -> HTTPException:
    return HTTPException(e.status, {"error": e.code, "detail": e.message})


# ---- agents ------------------------------------------------------------------------------------------------------
async def _agent_stats(s: AsyncSession) -> dict[str, dict[str, Any]]:
    q = select(AgentExecution.agent_id, func.count(), func.count().filter(AgentExecution.status.in_(("SUCCEEDED", "WAITING_APPROVAL"))),
               func.count().filter(AgentExecution.status == "FAILED"), func.avg(AgentExecution.duration_ms),
               func.sum(AgentExecution.denied_calls), func.sum(AgentExecution.tokens_in + AgentExecution.tokens_out),
               func.sum(AgentExecution.tool_calls)).group_by(AgentExecution.agent_id)
    return {r[0]: {"executions": r[1], "succeeded": r[2], "failed": r[3], "avg_duration_ms": round(float(r[4] or 0), 1),
                   "denied_tool_calls": int(r[5] or 0), "tokens": int(r[6] or 0), "tool_calls": int(r[7] or 0)}
            for r in (await s.execute(q)).all()}


@router.get("/agents")
async def agents(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    stats = await _agent_stats(s)
    processing = dict((await s.execute(select(EventProcessing.consumer, func.count()).group_by(EventProcessing.consumer))).all())
    out = []
    for a in (await s.execute(select(AgentRecord).order_by(AgentRecord.id))).scalars().all():
        out.append({**row(a), "health": agent_health(a), "kind": "adk_agent" if a.id in WORKER_IDS else "service",
                    "events_processed": processing.get(a.id, 0),
                    **stats.get(a.id, {"executions": 0, "succeeded": 0, "failed": 0, "avg_duration_ms": 0,
                                       "denied_tool_calls": 0, "tokens": 0, "tool_calls": 0})})
    return out


@router.get("/agents/{agent_id}")
async def agent(agent_id: str, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    a = await s.get(AgentRecord, agent_id)
    if a is None:
        raise HTTPException(404, {"error": "not_found"})
    stats = (await _agent_stats(s)).get(agent_id, {})
    return {**row(a), "health": agent_health(a), **stats}


@router.get("/agents/{agent_id}/executions")
async def agent_executions(agent_id: str, limit: int = 50, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return rows((await s.execute(select(AgentExecution).where(AgentExecution.agent_id == agent_id)
                                 .order_by(AgentExecution.started_at.desc()).limit(min(limit, 500)))).scalars().all())


@router.get("/executions/{execution_id}")
async def execution(execution_id: int, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    e = await s.get(AgentExecution, execution_id)
    if e is None:
        raise HTTPException(404, {"error": "not_found"})
    return row(e)


class RunBody(BaseModel):
    input: str | None = None


async def _command(request: Request, agent_id: str, command: str, user: User, text: str | None = None) -> dict[str, Any]:
    if agent_id not in WORKER_IDS:
        raise HTTPException(404, {"error": "not_an_agent", "detail": f"Agents: {sorted(WORKER_IDS)}"})
    ev = make_event("AgentCommand", AgentCommand(command=command, agent_id=agent_id, input=text,  # type: ignore[arg-type]
                                                 requested_by=user.username),
                    source="dashboard", correlation_id=f"cmd-{command}-{agent_id}-{datetime.now(UTC):%H%M%S}")
    await request.app.state.producer.publish(ev, key=agent_id)
    return {"accepted": True, "event_id": ev.event_id, "correlation_id": ev.correlation_id}


@router.post("/agents/{agent_id}/run", status_code=202)
async def run_agent(agent_id: str, request: Request, body: RunBody | None = None,
                    user: User = Depends(current_user)) -> dict[str, Any]:
    """Asks the agent's own worker (over the agent-commands topic) to run once with this input."""
    return await _command(request, agent_id, "run", user, body.input if body else None)


@router.post("/agents/{agent_id}/governance-probe", status_code=202)
async def probe(agent_id: str, request: Request, user: User = Depends(current_user)) -> dict[str, Any]:
    """The agent's worker runs it with a scripted adversarial model that tries a sensitive tool; the ADK must refuse."""
    return await _command(request, agent_id, "governance_probe", user)


@router.post("/agents/{agent_id}/restart-consumer", status_code=202)
async def restart_consumer(agent_id: str, request: Request, user: User = Depends(current_user)) -> dict[str, Any]:
    return await _command(request, agent_id, "restart_consumer", user)


# ---- incidents ---------------------------------------------------------------------------------------------------
@router.get("/incidents")
async def incidents(status: str | None = None, limit: int = 100, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(Incident).order_by(Incident.created_at.desc()).limit(min(limit, 500))
    if status:
        q = q.where(Incident.status.in_(status.upper().split(",")))
    items = (await s.execute(q)).scalars().all()
    counts = dict((await s.execute(select(IncidentAlert.incident_id, func.count()).where(
        IncidentAlert.incident_id.in_([i.id for i in items])).group_by(IncidentAlert.incident_id))).all()) if items else {}
    return [{**row(i), "alert_count": counts.get(i.id, 0)} for i in items]


@router.get("/incidents/{incident_id}")
async def incident(incident_id: str, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    inc = await s.get(Incident, incident_id)
    if inc is None:
        raise HTTPException(404, {"error": "not_found"})
    alerts = (await s.execute(select(IncidentAlert).where(IncidentAlert.incident_id == incident_id)
                              .order_by(IncidentAlert.linked_at))).scalars().all()
    approvals = (await s.execute(select(Approval).where(Approval.incident_id == incident_id)
                                 .order_by(Approval.created_at))).scalars().all()
    actions = (await s.execute(select(Action).where(Action.incident_id == incident_id))).scalars().all()
    ids = [incident_id, *(a.id for a in approvals), *(a.id for a in actions)]
    timeline = (await s.execute(select(AuditLog).where(or_(AuditLog.entity_id.in_(ids),
                                                           AuditLog.correlation_id == inc.correlation_id))
                                .order_by(AuditLog.ts))).scalars().all()
    runs = (await s.execute(select(AgentExecution).where(AgentExecution.correlation_id == inc.correlation_id)
                            .order_by(AgentExecution.started_at))).scalars().all()
    return {**row(inc), "alerts": rows(alerts), "approvals": rows(approvals), "actions": rows(actions),
            "timeline": rows(timeline), "agent_executions": rows(runs, exclude={"telemetry"})}


class NoteBody(BaseModel):
    note: str | None = Field(None, max_length=2000)


@router.post("/incidents/{incident_id}/resolve")
async def resolve_incident(incident_id: str, request: Request, body: NoteBody | None = None,
                           user: User = Depends(require_role("risk_manager"))) -> dict[str, Any]:
    async with request.app.state.sessions() as s, s.begin():
        inc = await s.get(Incident, incident_id, with_for_update=True)
        if inc is None:
            raise HTTPException(404, {"error": "not_found"})
        if inc.status == "RESOLVED":
            return row(inc)
        if inc.status == "AWAITING_APPROVAL":
            raise HTTPException(409, {"error": "awaiting_approval", "detail": "Decide the pending approval first."})
        inc.status, inc.resolved_at, inc.updated_at = "RESOLVED", datetime.now(UTC), datetime.now(UTC)
        audit(s, actor=user.username, actor_type="human", action="INCIDENT_RESOLVED", entity_type="incident",
              entity_id=inc.id, correlation_id=inc.correlation_id, note=body.note if body else None)
        from app.agents.incident_agent.tools import incident_event
        out = incident_event("IncidentResolved", inc, 0, "resolved by a person")
        snapshot = row(inc)
    await request.app.state.producer.publish(out, key=incident_id)
    return snapshot


# ---- approvals and actions ---------------------------------------------------------------------------------------
@router.get("/approvals")
async def approvals(status: str | None = None, limit: int = 100, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(Approval, Incident.title, Incident.severity, Incident.status).outerjoin(
        Incident, Incident.id == Approval.incident_id).where(Approval.status != "DRAFT").order_by(
        Approval.created_at.desc()).limit(min(limit, 500))
    if status:
        q = q.where(Approval.status.in_(status.upper().split(",")))
    return [{**row(a), "incident_title": t, "incident_severity": sev, "incident_status": st}
            for a, t, sev, st in (await s.execute(q)).all()]


class DecisionBody(BaseModel):
    note: str | None = Field(None, max_length=2000)


@router.post("/approvals/{approval_id}/approve")
async def approve(approval_id: str, request: Request, body: DecisionBody | None = None,
                  user: User = Depends(current_user)) -> dict[str, Any]:
    try:
        ap = await decide(request.app.state.sessions, request.app.state.producer, approval_id, approve=True,
                          reviewer=user.username, note=body.note if body else None)
    except ApprovalError as e:
        raise approval_http(e) from e
    return row(ap)


@router.post("/approvals/{approval_id}/reject")
async def reject(approval_id: str, request: Request, body: DecisionBody | None = None,
                 user: User = Depends(current_user)) -> dict[str, Any]:
    try:
        ap = await decide(request.app.state.sessions, request.app.state.producer, approval_id, approve=False,
                          reviewer=user.username, note=body.note if body else None)
    except ApprovalError as e:
        raise approval_http(e) from e
    return row(ap)


@router.get("/actions")
async def actions(limit: int = 100, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(Action, Approval.reviewer, Approval.kind).join(Approval, Approval.id == Action.approval_id).order_by(
        Action.created_at.desc()).limit(min(limit, 500))
    return [{**row(a), "approved_by": rev, "kind": kind} for a, rev, kind in (await s.execute(q)).all()]


@router.post("/actions/{action_id}/execute")
async def execute(action_id: str, request: Request, user: User = Depends(require_role("risk_manager"))) -> dict[str, Any]:
    """Re-drive an approved action. The same approval validation applies: no approval, no execution."""
    try:
        a = await execute_action(request.app.state.sessions, request.app.state.producer, action_id,
                                 executor=f"api:{user.username}")
    except ApprovalError as e:
        raise approval_http(e) from e
    return row(a)


# ---- events, dead letters, audit ---------------------------------------------------------------------------------
@router.get("/events")
async def events(event_type: str | None = None, source: str | None = None, consumer: str | None = None,
                 correlation_id: str | None = None, include_ticks: bool = False, limit: int = 200,
                 s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(EventRecord).order_by(EventRecord.ts.desc()).limit(min(limit, 1000))
    if event_type:
        q = q.where(EventRecord.event_type.in_(event_type.split(",")))
    elif not include_ticks and not correlation_id:
        q = q.where(EventRecord.event_type != "MarketTick")
    if source:
        q = q.where(EventRecord.source == source)
    if correlation_id:
        q = q.where(EventRecord.correlation_id == correlation_id)
    if consumer:
        q = q.where(EventRecord.event_id.in_(select(EventProcessing.event_id).where(EventProcessing.consumer == consumer)))
    items = (await s.execute(q)).scalars().all()
    proc: dict[str, list[dict[str, Any]]] = {}
    if items:
        for p in (await s.execute(select(EventProcessing).where(
                EventProcessing.event_id.in_([e.event_id for e in items])))).scalars().all():
            proc.setdefault(p.event_id, []).append({"consumer": p.consumer, "status": p.status, "attempts": p.attempts,
                                                    "duplicates": p.duplicates, "latency_ms": p.latency_ms,
                                                    "last_error": p.last_error})
    return [{**row(e), "consumers": proc.get(e.event_id, [])} for e in items]


@router.get("/events/types")
async def event_types(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return [{"event_type": t, "source": src, "count": c} for t, src, c in (await s.execute(
        select(EventRecord.event_type, EventRecord.source, func.count()).group_by(EventRecord.event_type, EventRecord.source)
        .order_by(EventRecord.event_type))).all()]


@router.get("/events/dead-letters")
async def dead_letters(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return rows((await s.execute(select(DeadLetter).order_by(DeadLetter.created_at.desc()).limit(200))).scalars().all())


@router.post("/events/dead-letters/{dl_id}/replay")
async def replay(dl_id: int, request: Request, user: User = Depends(require_role("risk_manager"))) -> dict[str, Any]:
    async with request.app.state.sessions() as s, s.begin():
        dl = await s.get(DeadLetter, dl_id, with_for_update=True)
        if dl is None:
            raise HTTPException(404, {"error": "not_found"})
        try:
            event = EventEnvelope.model_validate(dl.raw)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(422, {"error": "not_replayable", "detail": "The message is not a valid event."}) from e
        # let only the consumer that failed process it again; every other consumer skips it as a duplicate
        await s.execute(delete(EventProcessing).where(EventProcessing.consumer == dl.consumer,
                                                      EventProcessing.event_id == dl.event_id))
        dl.replayed_at = datetime.now(UTC)
        audit(s, actor=user.username, actor_type="human", action="DEAD_LETTER_REPLAYED", entity_type="event",
              entity_id=dl.event_id, correlation_id=event.correlation_id, consumer=dl.consumer)
    await request.app.state.producer.publish(event)
    return {"replayed": True, "event_id": event.event_id, "consumer": dl.consumer}


@router.get("/events/{event_id}")
async def event_detail(event_id: str, s: AsyncSession = Depends(db)) -> dict[str, Any]:
    e = await s.get(EventRecord, event_id)
    if e is None:
        raise HTTPException(404, {"error": "not_found"})
    proc = (await s.execute(select(EventProcessing).where(EventProcessing.event_id == event_id))).scalars().all()
    return {**row(e), "consumers": rows(proc)}


@router.get("/audit")
async def audit_log(entity_type: str | None = None, entity_id: str | None = None, correlation_id: str | None = None,
                    action: str | None = None, limit: int = 200, s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(AuditLog).order_by(AuditLog.ts.desc()).limit(min(limit, 1000))
    if entity_type:
        q = q.where(AuditLog.entity_type == entity_type)
    if entity_id:
        q = q.where(AuditLog.entity_id == entity_id)
    if correlation_id:
        q = q.where(AuditLog.correlation_id == correlation_id)
    if action:
        q = q.where(AuditLog.action.like(f"{action}%"))
    return rows((await s.execute(q)).scalars().all())


# ---- system / reliability demo -----------------------------------------------------------------------------------
@router.get("/users")
async def users(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return rows((await s.execute(select(User).order_by(User.id))).scalars().all())


@router.get("/system/consumers")
async def consumers(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    q = select(EventProcessing.consumer, EventProcessing.status, func.count(), func.sum(EventProcessing.attempts),
               func.sum(EventProcessing.duplicates), func.avg(EventProcessing.latency_ms)).group_by(
        EventProcessing.consumer, EventProcessing.status)
    out: dict[str, dict[str, Any]] = {}
    for consumer, status, count, attempts, dups, lat in (await s.execute(q)).all():
        c = out.setdefault(consumer, {"consumer": consumer, "by_status": {}, "attempts": 0, "duplicates": 0,
                                      "avg_latency_ms": None})
        c["by_status"][status] = count
        c["attempts"] += int(attempts or 0)
        c["duplicates"] += int(dups or 0)
        c["retries"] = c["attempts"] - sum(c["by_status"].values())
        if status == "PROCESSED" and lat is not None:
            c["avg_latency_ms"] = round(float(lat), 1)
    return sorted(out.values(), key=lambda c: c["consumer"])


class FaultBody(BaseModel):
    consumer: str
    event_type: str | None = None
    count: int = Field(1, ge=1, le=20)
    note: str = ""


@router.get("/system/faults")
async def faults(s: AsyncSession = Depends(db)) -> list[dict[str, Any]]:
    return rows((await s.execute(select(FaultInjection).order_by(FaultInjection.id.desc()).limit(50))).scalars().all())


@router.post("/system/faults", status_code=201)
async def add_fault(body: FaultBody, request: Request, user: User = Depends(require_role("risk_manager"))) -> dict[str, Any]:
    """The next `count` attempts of `consumer` (optionally only for `event_type`) fail. count < max attempts: the
    retry succeeds. count >= max attempts: the event is dead-lettered."""
    async with request.app.state.sessions() as s, s.begin():
        f = FaultInjection(consumer=body.consumer, event_type=body.event_type, remaining=body.count,
                           note=body.note or f"injected by {user.username}")
        s.add(f)
        audit(s, actor=user.username, actor_type="human", action="FAULT_INJECTED", entity_type="consumer",
              entity_id=body.consumer, event_type=body.event_type, count=body.count)
        await s.flush()
        return row(f)


@router.delete("/system/faults")
async def clear_faults(request: Request, user: User = Depends(require_role("risk_manager"))) -> dict[str, Any]:
    async with request.app.state.sessions() as s, s.begin():
        n = (await s.execute(delete(FaultInjection))).rowcount
    return {"cleared": n}


class DuplicateBody(BaseModel):
    event_id: str


@router.post("/system/duplicate")
async def duplicate(body: DuplicateBody, request: Request, user: User = Depends(current_user)) -> dict[str, Any]:
    """Publish a stored event again with the SAME event_id: every consumer must skip it as a duplicate."""
    async with request.app.state.sessions() as s:
        e = await s.get(EventRecord, body.event_id)
    if e is None:
        raise HTTPException(404, {"error": "not_found"})
    env = EventEnvelope(event_id=e.event_id, event_type=e.event_type, timestamp=e.ts, source=e.source,
                        correlation_id=e.correlation_id, causation_id=e.causation_id, payload=e.payload)
    await request.app.state.producer.publish(env)
    return {"republished": e.event_id, "topic": e.topic}


class PoisonBody(BaseModel):
    topic: str = "risk-alerts"
    kind: str = Field("malformed", pattern="^(malformed|invalid_payload)$")


@router.post("/system/poison")
async def poison(body: PoisonBody, request: Request, user: User = Depends(current_user)) -> dict[str, Any]:
    """Publish a message no consumer can process: it must end in the dead-letter queue, not block the partition."""
    if body.topic not in ALL_TOPICS:
        raise HTTPException(422, {"error": "unknown_topic"})
    if body.kind == "malformed":
        await request.app.state.producer.publish_raw(body.topic, b'{"this is": "not an event envelope"')
        return {"published": "malformed bytes", "topic": body.topic}
    env = EventEnvelope(event_type="RiskAlert", source="poison-demo", correlation_id="poison-demo",
                        payload={"alert_id": "RSK-POISON", "severity": "EXTREME"})
    await request.app.state.producer.publish(env)
    return {"published": "invalid payload", "event_id": env.event_id, "topic": env.topic}
