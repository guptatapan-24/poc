"""Incident Coordinator tools. propose_action validates a recommendation before any human sees it;
request_action_approval is gated by the ADK's approval interrupt and only runs after a person approved."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from adk import requires
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select

from app.agents.common import ToolDeps, dumps, restricted_tools
from app.agents.risk_agent.tools import strategy_risk
from app.core.ids import new_id
from app.events.schemas import ActionType, IncidentPayload, Severity, make_event
from app.models import Approval, Incident, IncidentAlert, Order, Strategy
from app.services.actions import action_event, create_for_approval
from app.services.audit import audit


class IncidentReport(BaseModel):
    incident_id: str
    summary: str = Field(min_length=20, max_length=3000)
    root_cause: str = Field(min_length=5, max_length=2000)
    impact: str = Field(min_length=5, max_length=2000)
    findings: list[str] = Field(min_length=1, max_length=12)
    recommended_actions: list[str] = Field(default_factory=list, max_length=6)
    confidence: Literal["low", "medium", "high"] = "medium"

    @field_validator("confidence", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v


class ActionProposal(BaseModel):
    incident_id: str
    action_type: ActionType
    target_id: str
    reason: str = Field(min_length=10, max_length=2000)
    risk_assessment: str = Field(min_length=10, max_length=2000)
    new_limit: float | None = None

    @field_validator("action_type", mode="before")
    @classmethod
    def _canonical(cls, v: object) -> object:  # models write "pause_strategy" or "Pause Strategy"
        return v.strip().upper().replace(" ", "_").replace("-", "_") if isinstance(v, str) else v

    @field_validator("target_id", "incident_id", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


def incident_event(event_type: str, inc: Incident, alert_count: int, change: str):
    return make_event(event_type, IncidentPayload(
        incident_id=inc.id, title=inc.title, severity=Severity(inc.severity), status=inc.status, category=inc.category,
        affected_strategy_id=inc.affected_strategy_id, affected_symbols=inc.affected_symbols or [],
        alert_count=alert_count, change=change), source="incident_coordinator", correlation_id=inc.correlation_id)


async def store_report(deps: ToolDeps, report: IncidentReport, source: str) -> str:
    async with deps.sessions() as s, s.begin():
        inc = await s.get(Incident, report.incident_id, with_for_update=True)
        if inc is None:
            return dumps({"error": f"unknown incident {report.incident_id}"})
        inc.investigation = {**report.model_dump(), "generated_at": datetime.now(UTC).isoformat()}
        inc.analysis_source = source
        inc.updated_at = datetime.now(UTC)
        alerts = len((await s.execute(select(IncidentAlert.id).where(IncidentAlert.incident_id == inc.id))).all())
        audit(s, actor="incident_coordinator", actor_type="agent", action="INCIDENT_REPORT_GENERATED",
              entity_type="incident", entity_id=inc.id, correlation_id=inc.correlation_id, analysis_source=source)
        await deps.publisher.publish(incident_event("IncidentReportGenerated", inc, alerts, "investigation report"),
                                     key=inc.id)
    return dumps({"status": "stored", "incident_id": report.incident_id})


def build_tools(deps: ToolDeps) -> list:
    @requires("incident:read")
    async def get_incident_details(incident_id: str) -> str:
        """The incident, its correlated alerts and the policy recommendation."""
        async with deps.sessions() as s:
            inc = await s.get(Incident, incident_id)
            if inc is None:
                return dumps({"error": f"unknown incident {incident_id}"})
            alerts = (await s.execute(select(IncidentAlert).where(IncidentAlert.incident_id == incident_id)
                                      .order_by(IncidentAlert.linked_at))).scalars().all()
        return dumps({"incident_id": inc.id, "title": inc.title, "severity": inc.severity, "status": inc.status,
                      "category": inc.category, "affected_strategy_id": inc.affected_strategy_id,
                      "affected_symbols": inc.affected_symbols, "findings": inc.findings,
                      "policy_recommendation": inc.recommendation,
                      "alerts": [{"kind": a.alert_kind, "type": a.alert_type, "severity": a.severity,
                                  "summary": a.summary, "alert_id": a.alert_id} for a in alerts]})

    @requires("portfolio:read")
    async def get_strategy_state(strategy_id: str) -> str:
        """A strategy's status, limits, exposure, P&L, positions and working orders."""
        return dumps(await strategy_risk(deps, strategy_id))

    @requires("incident:write")
    async def submit_incident_report(incident_id: str, summary: str, root_cause: str, impact: str, findings: list[str],
                                     recommended_actions: list[str], confidence: str = "medium") -> str:
        """Store the investigation report of an incident."""
        try:
            report = IncidentReport(incident_id=incident_id, summary=summary, root_cause=root_cause, impact=impact,
                                    findings=findings, recommended_actions=recommended_actions,
                                    confidence=confidence)  # type: ignore[arg-type]
        except ValidationError as e:
            return dumps({"error": "invalid report", "details": e.errors(include_url=False)[:3]})
        return await store_report(deps, report, deps.analysis_source)

    @requires("approval:request")
    async def propose_action(incident_id: str, action_type: str, target_id: str, reason: str, risk_assessment: str,
                             new_limit: float | None = None) -> str:
        """Validate a corrective action for an incident and create a proposal. Returns a proposal_id to pass to
        request_action_approval. action_type: PAUSE_STRATEGY, CANCEL_ORDER, MODIFY_EXPOSURE_LIMIT, EMERGENCY_STOP."""
        try:
            p = ActionProposal(incident_id=incident_id, action_type=action_type, target_id=target_id,  # type: ignore[arg-type]
                               reason=reason, risk_assessment=risk_assessment, new_limit=new_limit)
        except ValidationError as e:
            return dumps({"error": "invalid proposal", "details": e.errors(include_url=False)[:3]})
        async with deps.sessions() as s, s.begin():
            inc = await s.get(Incident, p.incident_id)
            if inc is None or inc.status not in ("OPEN", "INVESTIGATING"):
                return dumps({"error": "the incident is unknown or not open for new actions"})
            related_orders = {a.data.get("order_id") for a in (await s.execute(select(IncidentAlert).where(
                IncidentAlert.incident_id == inc.id))).scalars().all() if a.data.get("order_id")}
            params: dict = {}
            if p.action_type in (ActionType.PAUSE_STRATEGY, ActionType.MODIFY_EXPOSURE_LIMIT):
                strat = await s.get(Strategy, p.target_id)
                if strat is None:
                    return dumps({"error": f"unknown strategy {p.target_id}"})
                if p.target_id != inc.affected_strategy_id:
                    return dumps({"error": "the strategy is not affected by this incident"})
                if p.action_type == ActionType.PAUSE_STRATEGY and strat.status != "ACTIVE":
                    return dumps({"error": f"strategy is already {strat.status}"})
                if p.action_type == ActionType.MODIFY_EXPOSURE_LIMIT:
                    if not p.new_limit or p.new_limit <= 0:
                        return dumps({"error": "new_limit must be a positive amount"})
                    params["new_limit"] = p.new_limit
                params["strategy_id"] = p.target_id
            elif p.action_type == ActionType.CANCEL_ORDER:
                order = await s.get(Order, p.target_id)
                if order is None or order.status not in ("NEW", "PENDING", "PARTIALLY_FILLED"):
                    return dumps({"error": "the order is unknown or no longer working"})
                if p.target_id not in related_orders:
                    return dumps({"error": "the order is not part of this incident"})
                params["order_id"] = p.target_id
            elif p.action_type == ActionType.EMERGENCY_STOP:
                if inc.severity != "CRITICAL":
                    return dumps({"error": "an emergency stop needs a CRITICAL incident"})
                p.target_id = "ALL"
            key = f"{inc.id}:{p.action_type.value}:{p.target_id}"
            existing = (await s.execute(select(Approval).where(Approval.dedupe_key == key))).scalar_one_or_none()
            if existing is not None:
                if existing.status == "DRAFT":
                    return dumps({"proposal_id": existing.id, "status": "DRAFT",
                                  "next": "call request_action_approval with this proposal_id"})
                return dumps({"error": f"this action was already requested for this incident ({existing.status})",
                              "proposal_id": existing.id})
            ap = Approval(id=new_id("APR"), incident_id=inc.id, action_type=p.action_type.value, action_params=params,
                          target_id=p.target_id, requesting_agent="incident_coordinator", reason=p.reason,
                          risk_assessment=p.risk_assessment, status="DRAFT", correlation_id=inc.correlation_id,
                          dedupe_key=key)
            s.add(ap)
            audit(s, actor="incident_coordinator", actor_type="agent", action="ACTION_PROPOSED", entity_type="approval",
                  entity_id=ap.id, correlation_id=inc.correlation_id, incident_id=inc.id,
                  action_type=p.action_type.value, target_id=p.target_id)
        return dumps({"proposal_id": ap.id, "status": "DRAFT", "next": "call request_action_approval with this proposal_id"})

    @requires("approval:request")
    async def request_action_approval(proposal_id: str) -> str:
        """Ask a human to approve a proposed action. The run pauses until a person decides. Once approved, the action
        is handed to the Action Service, which validates the approval again and executes it."""
        async with deps.sessions() as s, s.begin():
            ap = (await s.execute(select(Approval).where(Approval.id == proposal_id).with_for_update())).scalar_one_or_none()
            if ap is None:
                return dumps({"error": f"unknown proposal {proposal_id}"})
            if ap.status != "APPROVED":  # the ADK resumed us; the durable decision must agree
                return dumps({"status": ap.status, "error": "no recorded human approval; nothing was queued"})
            action, created = await create_for_approval(s, ap)
            if created:
                audit(s, actor="incident_coordinator", actor_type="agent", action="ACTION_QUEUED", entity_type="action",
                      entity_id=action.id, correlation_id=ap.correlation_id, approval_id=ap.id, reviewer=ap.reviewer)
                await deps.publisher.publish(action_event("ActionApproved", action, source="incident_coordinator"),
                                             key=ap.incident_id)
        return dumps({"status": "approved", "action_id": action.id, "approved_by": ap.reviewer,
                      "next": "the Action Service validates the approval and executes the action"})

    return [get_incident_details, get_strategy_state, submit_incident_report, propose_action, request_action_approval,
            *restricted_tools(deps)]


def expiry(minutes: int) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=minutes)
