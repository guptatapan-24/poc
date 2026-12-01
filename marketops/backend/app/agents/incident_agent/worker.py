"""Incident Coordinator worker.

Consumes market-anomalies, risk-alerts, execution-alerts (alerts), approval-events (human decisions) and
action-events (execution results). It never calls another agent: everything it knows arrives as events.

Flow per incident:
  alert -> correlate (deterministic; idempotent per alert event) -> IncidentCreated/Updated
  quiet for INVESTIGATION_SETTLE_SECONDS -> ADK investigation run -> report + proposal -> request_action_approval
  -> ADK interrupt (run waits, checkpointed) -> approval row PENDING + ApprovalRequested
  ApprovalDecided -> Agent.aapprove(run, approval, approve|reject) -> tool runs -> ActionApproved
  ActionExecuted -> incident MITIGATED
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from adk.runner import Conflict
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adk.offline_model import facts_block
from app.agents.common import AgentWorker
from app.agents.incident_agent import offline
from app.agents.incident_agent.tools import IncidentReport, build_tools, expiry, incident_event, store_report
from app.core.ids import new_id
from app.events import topics
from app.events.schemas import SEVERITY_RANK, ApprovalRequestedPayload, EventEnvelope, Severity, make_event
from app.models import Approval, Incident, IncidentAlert, Order, Strategy
from app.services.audit import audit
from app.services.correlation import MATCHABLE_STATUSES, IncidentView, Signal, assess, find_match

log = logging.getLogger("marketops.incident_coordinator")
ALERT_EVENTS = {"MarketAnomalyDetected", "RiskAlert", "OrderExecutionDelayed", "ExecutionAlert"}
INSTRUCTION = "Investigate this incident, write the report and, if the policy recommends an action, request approval."
FOLLOWUP = ("The policy recommends the action in the facts and no approval has been requested yet. Call propose_action "
            "and then request_action_approval.")


def to_signal(event: EventEnvelope) -> Signal:
    p = event.payload
    common = dict(event_id=event.event_id, correlation_id=event.correlation_id, ts=event.timestamp,
                  severity=p["severity"], data=p)
    if event.event_type == "MarketAnomalyDetected":
        return Signal(kind="MARKET_ANOMALY", alert_id=p["anomaly_id"], alert_type=p["anomaly_type"],
                      summary=f"{p['symbol']}: {p['description']}", symbols=[p["symbol"]], **common)
    if event.event_type == "RiskAlert":
        return Signal(kind="RISK", alert_id=p["alert_id"], alert_type=p["alert_type"],
                      summary=f"{p['strategy_name']}: {p['description']}", symbols=p["symbols"],
                      strategy_id=p["strategy_id"], **common)
    return Signal(kind="EXECUTION", alert_id=p["alert_id"], alert_type=p["alert_type"], summary=p["description"],
                  symbols=[p["symbol"]] if p.get("symbol") else [], strategy_id=p.get("strategy_id"),
                  order_id=p.get("order_id"), **common)


def from_row(a: IncidentAlert) -> Signal:
    d = a.data or {}
    return Signal(kind=a.alert_kind, alert_id=a.alert_id, event_id=a.alert_event_id, alert_type=a.alert_type,
                  severity=a.severity, correlation_id="", ts=a.linked_at, summary=a.summary,
                  symbols=d.get("symbols") or ([d["symbol"]] if d.get("symbol") else []),
                  strategy_id=d.get("strategy_id"), order_id=d.get("order_id"), data=d)


class IncidentCoordinatorWorker(AgentWorker):
    agent_id = "incident_coordinator"
    package = "incident_agent"
    name = "Incident Coordinator"
    description = "Correlates alerts into incidents, investigates them and requests human approval for actions."
    topics = [topics.MARKET_ANOMALIES, topics.RISK_ALERTS, topics.EXECUTION_ALERTS, topics.APPROVAL_EVENTS,
              topics.ACTION_EVENTS]

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.lock = asyncio.Lock()  # correlation and investigation never interleave on one incident

    def tools(self) -> list[Any]:
        return build_tools(self.deps)

    def policy(self) -> Any:
        return offline.policy

    async def handle(self, event: EventEnvelope) -> None:
        if event.event_type in ALERT_EVENTS:
            await self.correlate(event)
        elif event.event_type == "ApprovalDecided":
            await self.on_decision(event)
        elif event.event_type in ("ActionExecuted", "ActionFailed"):
            await self.on_action_result(event)

    # ---- correlation ---------------------------------------------------------------------------------------------
    async def correlate(self, event: EventEnvelope) -> str | None:
        signal = to_signal(event)
        async with self.lock:
            async with self.sessions() as s, s.begin():
                if (await s.execute(select(IncidentAlert.id).where(IncidentAlert.alert_event_id == event.event_id))).first():
                    return None  # already correlated: duplicate delivery
                since = datetime.now(UTC) - timedelta(seconds=self.settings.correlation_window_seconds)
                rows = (await s.execute(select(Incident).where(Incident.status.in_(MATCHABLE_STATUSES),
                                                               Incident.last_alert_at >= since)
                                        .order_by(Incident.created_at))).scalars().all()
                views = [IncidentView(i.id, i.status, i.category, i.correlation_id, i.affected_strategy_id,
                                      i.affected_symbols or [], i.last_alert_at) for i in rows]
                match = find_match(signal, views, self.settings.correlation_window_seconds)
                created = match is None
                if created:
                    inc = Incident(id=new_id("INC"), title="(correlating)", severity=signal.severity, status="OPEN",
                                   category="MARKET", correlation_id=signal.correlation_id, affected_symbols=[],
                                   findings=[])
                    s.add(inc)
                    await s.flush()
                else:
                    inc = await s.get(Incident, match.id, with_for_update=True)  # type: ignore[union-attr]
                s.add(IncidentAlert(incident_id=inc.id, alert_event_id=event.event_id, alert_id=signal.alert_id,
                                    alert_kind=signal.kind, alert_type=signal.alert_type, severity=signal.severity,
                                    summary=signal.summary, data=signal.data))
                await s.flush()
                change = await self._reassess(s, inc, f"{signal.kind.lower()} alert {signal.alert_id} linked")
                count = (await s.execute(select(func.count()).where(IncidentAlert.incident_id == inc.id))).scalar_one()
                audit(s, actor=self.agent_id, actor_type="agent",
                      action="INCIDENT_CREATED" if created else "INCIDENT_ALERT_LINKED", entity_type="incident",
                      entity_id=inc.id, correlation_id=event.correlation_id, alert_id=signal.alert_id,
                      alert_kind=signal.kind, severity=inc.severity, title=inc.title)
                out = incident_event("IncidentCreated" if created else "IncidentUpdated", inc, count, change)
            await self.publisher.publish(out, key=inc.id)
            return inc.id

    async def _reassess(self, s: AsyncSession, inc: Incident, change: str) -> str:
        alerts = (await s.execute(select(IncidentAlert).where(IncidentAlert.incident_id == inc.id))).scalars().all()
        signals = [from_row(a) for a in alerts]
        names = dict((await s.execute(select(Strategy.id, Strategy.name))).all())
        order_ids = [x.order_id for x in signals if x.order_id]
        terminal = set((await s.execute(select(Order.id).where(Order.id.in_(order_ids), Order.status.notin_(
            ("NEW", "PENDING", "PARTIALLY_FILLED"))))).scalars().all()) if order_ids else set()
        a = assess(signals, names, terminal)
        old_rank = SEVERITY_RANK[Severity(inc.severity)] if inc.title != "(correlating)" else 0
        severity = a.severity if SEVERITY_RANK[a.severity] >= old_rank else Severity(inc.severity)
        rec = ({"action_type": a.recommendation.action_type.value, "target_id": a.recommendation.target_id,
                "params": a.recommendation.params, "rationale": a.recommendation.rationale}
               if a.recommendation else None)
        escalated = SEVERITY_RANK[severity] > old_rank
        if rec != inc.recommendation or escalated:
            inc.needs_investigation = inc.needs_investigation or a.needs_investigation
        inc.title, inc.category, inc.severity, inc.findings = a.title, a.category, severity.value, a.findings
        inc.affected_strategy_id, inc.affected_symbols, inc.recommendation = a.strategy_id, a.symbols, rec
        inc.last_alert_at = inc.updated_at = datetime.now(UTC)
        return change + (f"; severity {severity.value}" if escalated else "")

    # ---- investigation -------------------------------------------------------------------------------------------
    async def background(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self.expire_approvals()
                for incident_id in await self.due_investigations():
                    await self.investigate(incident_id)
            except Exception:  # noqa: BLE001
                log.exception("investigation loop failed")

    async def due_investigations(self) -> list[str]:
        settle = datetime.now(UTC) - timedelta(seconds=self.settings.investigation_settle_seconds)
        async with self.sessions() as s:
            return list((await s.execute(select(Incident.id).where(
                Incident.needs_investigation.is_(True), Incident.status.in_(("OPEN", "INVESTIGATING")),
                Incident.last_alert_at <= settle).order_by(Incident.created_at))).scalars().all())

    async def investigate(self, incident_id: str) -> None:
        async with self.lock:
            async with self.sessions() as s, s.begin():
                inc = await s.get(Incident, incident_id, with_for_update=True)
                if inc is None or not inc.needs_investigation:
                    return
                inc.needs_investigation, inc.investigated_severity, inc.status = False, inc.severity, "INVESTIGATING"
                count = (await s.execute(select(func.count()).where(IncidentAlert.incident_id == inc.id))).scalar_one()
                audit(s, actor=self.agent_id, actor_type="agent", action="INVESTIGATION_STARTED", entity_type="incident",
                      entity_id=inc.id, correlation_id=inc.correlation_id, severity=inc.severity)
                upd = incident_event("IncidentUpdated", inc, count, "investigation started")
                facts = {"incident_id": inc.id, "title": inc.title, "severity": inc.severity, "category": inc.category,
                         "strategy_id": inc.affected_strategy_id, "symbols": inc.affected_symbols,
                         "findings": inc.findings, "recommendation": inc.recommendation, "simulated": True}
                corr = inc.correlation_id
            await self.publisher.publish(upd, key=incident_id)
            try:
                outcome = await self.runtime.run(f"{INSTRUCTION}\n{facts_block(facts)}", purpose="investigate_incident",
                                                 correlation_id=corr)
                requested = await self.register_approvals(outcome.run, incident_id)
                follow_facts = facts_block({**facts, "followup": True})
                if facts["recommendation"] and not requested and not await self._already_requested(incident_id, facts):
                    # the model did not ask: remind it once, explicitly
                    follow = await self.runtime.run(f"{FOLLOWUP}\n{follow_facts}", purpose="request_approval_followup",
                                                    correlation_id=corr)
                    requested = await self.register_approvals(follow.run, incident_id)
                if facts["recommendation"] and not requested and not await self._already_requested(incident_id, facts) \
                        and self.runtime.fallback is not None:
                    # still not: the offline policy asks, through the same ADK interrupt (labelled as a fallback)
                    follow = await self.runtime.run(f"{FOLLOWUP}\n{follow_facts}", purpose="request_approval_followup",
                                                    correlation_id=corr, use_fallback=True)
                    requested = await self.register_approvals(follow.run, incident_id)
            except Exception:  # noqa: BLE001 - the incident still gets a deterministic report
                log.exception("investigation run failed")
                requested = False
            await self._finish_investigation(incident_id, facts, requested)

    async def _already_requested(self, incident_id: str, facts: dict[str, Any]) -> bool:
        rec = facts["recommendation"]
        key = f"{incident_id}:{rec['action_type']}:{rec['target_id']}"
        async with self.sessions() as s:
            row = (await s.execute(select(Approval.status).where(Approval.dedupe_key == key))).scalar_one_or_none()
        return row is not None and row != "DRAFT"

    async def _finish_investigation(self, incident_id: str, facts: dict[str, Any], requested: bool) -> None:
        async with self.sessions() as s:
            inc = await s.get(Incident, incident_id)
            has_report = inc is not None and inc.investigation is not None
        if not has_report:
            rec = facts.get("recommendation")
            await store_report(self.deps, IncidentReport(
                incident_id=incident_id, summary=f"{facts['title']} ({facts['severity']}), deterministic summary.",
                root_cause="Not determined by the agent; see the correlated alerts.", impact="See findings.",
                findings=facts["findings"][:12] or ["(no findings)"],
                recommended_actions=[f"{rec['action_type']} {rec['target_id']}"] if rec else []), "deterministic_fallback")
        async with self.sessions() as s, s.begin():
            inc = await s.get(Incident, incident_id, with_for_update=True)
            if inc is None:
                return
            if inc.status == "INVESTIGATING":
                inc.status = "AWAITING_APPROVAL" if requested else "OPEN"
            inc.updated_at = datetime.now(UTC)
            count = (await s.execute(select(func.count()).where(IncidentAlert.incident_id == inc.id))).scalar_one()
            out = incident_event("IncidentUpdated", inc, count,
                                 "awaiting human approval" if requested else "investigation complete")
        await self.publisher.publish(out, key=incident_id)

    async def register_approvals(self, run: Any, incident_id: str) -> bool:
        """The ADK interrupted the run on request_action_approval: make each interrupt a PENDING approval."""
        if run.status != "waiting_approval":
            return False
        requested = False
        for item in run.approvals:
            proposal_id = (item.args or {}).get("proposal_id") if item.tool == "request_action_approval" else None
            event = None
            async with self.sessions() as s, s.begin():
                ap = (await s.execute(select(Approval).where(Approval.id == proposal_id).with_for_update())).scalar_one_or_none() \
                    if proposal_id else None
                if ap is None or ap.status != "DRAFT" or ap.incident_id != incident_id:
                    invalid = True
                else:
                    invalid = False
                    now = datetime.now(UTC)
                    ap.status, ap.adk_run_id, ap.adk_approval_id = "PENDING", run.id, item.id
                    ap.requested_at, ap.expires_at = now, expiry(self.settings.approval_ttl_minutes)
                    audit(s, actor=self.agent_id, actor_type="agent", action="APPROVAL_REQUESTED", entity_type="approval",
                          entity_id=ap.id, correlation_id=ap.correlation_id, incident_id=incident_id,
                          action_type=ap.action_type, target_id=ap.target_id, adk_run_id=run.id,
                          adk_approval_id=item.id)
                    event = make_event("ApprovalRequested", ApprovalRequestedPayload(
                        approval_id=ap.id, incident_id=incident_id, action_type=ap.action_type,  # type: ignore[arg-type]
                        target_id=ap.target_id, requesting_agent=self.agent_id, reason=ap.reason),
                        source=self.agent_id, correlation_id=ap.correlation_id)
            if invalid:  # never show a person something that was not validated: answer the interrupt ourselves
                await self.runtime.resume_approval(run.id, item.id, "reject", by="system",
                                                   note="invalid or unknown proposal", correlation_id=None)
                continue
            await self.publisher.publish(event, key=incident_id)
            requested = True
        return requested

    # ---- decisions and results -----------------------------------------------------------------------------------
    async def on_decision(self, event: EventEnvelope) -> None:
        p = event.payload
        async with self.sessions() as s:
            ap = await s.get(Approval, p["approval_id"])
        if ap is None or not ap.adk_run_id or not ap.adk_approval_id:
            return
        run = self.runtime.get_run(ap.adk_run_id)
        if run is None or run.status != "waiting_approval":
            log.info("approval %s: ADK run already answered (%s); duplicate decision ignored", ap.id,
                     run.status if run else "unknown run")
            return
        decision = "approve" if ap.status == "APPROVED" else "reject"
        try:
            await self.runtime.resume_approval(ap.adk_run_id, ap.adk_approval_id, decision, by=ap.reviewer or "unknown",
                                               note=ap.decision_note, correlation_id=ap.correlation_id)
        except Conflict as e:  # already answered (duplicate decision event): nothing to do
            log.info("approval %s already applied to the ADK run: %s", ap.id, e)

    async def on_action_result(self, event: EventEnvelope) -> None:
        p = event.payload
        async with self.sessions() as s, s.begin():
            inc = await s.get(Incident, p["incident_id"], with_for_update=True)
            if inc is None:
                return
            ok = event.event_type == "ActionExecuted"
            note = (f"Action {p['action_type']} executed ({p['action_id']}): {p.get('result')}" if ok
                    else f"Action {p['action_type']} failed: {p.get('error')}")
            if note in (inc.findings or []):
                return  # duplicate
            inc.findings = [*(inc.findings or []), note]
            inc.status = "MITIGATED" if ok else "OPEN"
            inc.updated_at = datetime.now(UTC)
            count = (await s.execute(select(func.count()).where(IncidentAlert.incident_id == inc.id))).scalar_one()
            audit(s, actor=self.agent_id, actor_type="agent", action="INCIDENT_MITIGATED" if ok else "INCIDENT_ACTION_FAILED",
                  entity_type="incident", entity_id=inc.id, correlation_id=event.correlation_id, action_id=p["action_id"])
            out = incident_event("IncidentMitigated" if ok else "IncidentUpdated", inc, count, note)
        await self.publisher.publish(out, key=inc.id)

    async def expire_approvals(self) -> None:
        now = datetime.now(UTC)
        async with self.sessions() as s, s.begin():
            # PENDING past its deadline, or already marked EXPIRED by a late decision whose ADK run is unanswered
            rows = (await s.execute(select(Approval).where(
                ((Approval.status == "PENDING") & (Approval.expires_at < now))
                | ((Approval.status == "EXPIRED") & Approval.decided_at.is_(None)))
                .with_for_update(skip_locked=True))).scalars().all()
            expired = []
            for ap in rows:
                if ap.status == "PENDING":
                    audit(s, actor="system", actor_type="system", action="APPROVAL_EXPIRED", entity_type="approval",
                          entity_id=ap.id, correlation_id=ap.correlation_id)
                ap.status, ap.reviewer, ap.decided_at = "EXPIRED", "system", now
                inc = await s.get(Incident, ap.incident_id)
                if inc is not None and inc.status == "AWAITING_APPROVAL":
                    inc.status = "OPEN"
                expired.append((ap.adk_run_id, ap.adk_approval_id, ap.correlation_id))
        for run_id, approval_id, corr in expired:
            if run_id and approval_id:
                try:
                    await self.runtime.resume_approval(run_id, approval_id, "reject", by="system",
                                                       note="approval request expired", correlation_id=corr)
                except Conflict:
                    pass
