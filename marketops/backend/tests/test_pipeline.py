"""The required end-to-end scenario through every agent's real ADK run and the real database.

The broker is replaced by handing each published event to the next worker's handler, exactly as its consumer would.
(test_kafka.py covers the broker itself.) Offline mode: the ADK graph runs with the rule-based policy model.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, update

from app.agents.incident_agent.worker import IncidentCoordinatorWorker
from app.agents.market_agent.worker import MarketAgentWorker
from app.agents.risk_agent.worker import RiskAgentWorker
from app.approvals.service import decide
from app.events.schemas import MarketTick, make_event
from app.models import Action, AgentExecution, Approval, AuditLog, Incident, Instrument, Position, Strategy
from app.services.action_worker import ActionService

CORR = "scn-crash-test-reliance"


async def build(settings, db, publisher):
    market, risk, coord = (MarketAgentWorker(settings, db, publisher), RiskAgentWorker(settings, db, publisher),
                           IncidentCoordinatorWorker(settings, db, publisher))
    for w in (market, risk, coord):
        await w.runtime.register(name=w.name, description="")
    return market, risk, coord


async def crash(market, db):
    """60 quiet ticks, then RELIANCE falls 5.5 % in 8 ticks on 5x volume; the strategy has been buying the dip."""
    t0 = datetime.now(UTC) - timedelta(seconds=70)
    price = 1285.0
    for i in range(68):
        crashing = i >= 60
        if crashing:
            price *= 0.993
        tick = MarketTick(symbol="RELIANCE", price=round(price, 2), volume=45000 if crashing else 9000,
                          bid=price - 0.2, ask=price + 0.2, prev_close=1285.0, scenario="crash" if crashing else "normal")
        ev = make_event("MarketTick", tick, source="market-simulator", correlation_id=CORR if crashing else f"tick-{i}")
        await market.handle(ev.model_copy(update={"timestamp": t0 + timedelta(seconds=i)}))
    async with db() as s, s.begin():  # what the simulator persisted meanwhile
        await s.execute(update(Instrument).where(Instrument.symbol == "RELIANCE").values(last_price=Decimal(str(round(price, 2)))))
        await s.execute(update(Position).where(Position.strategy_id == "STRAT-MR-01", Position.symbol == "RELIANCE")
                        .values(quantity=950, avg_price=Decimal("1262.00")))


async def scenario_until_approval(settings, db, publisher):
    market, risk, coord = await build(settings, db, publisher)
    await crash(market, db)
    anomalies = publisher.of_type("MarketAnomalyDetected")
    for a in anomalies:
        await risk.handle(a)
    for e in [*anomalies, *publisher.of_type("RiskAlert")]:
        await coord.correlate(e)
    for incident_id in await coord.due_investigations():
        await coord.investigate(incident_id)
    return market, risk, coord


async def test_market_crash_end_to_end(db, settings, publisher):
    market, risk, coord = await scenario_until_approval(settings, db, publisher)

    # 5-7. the market agent detected the move and published MarketAnomalyDetected (via its ADK run)
    anomalies = publisher.of_type("MarketAnomalyDetected")
    move = [a for a in anomalies if a.payload["anomaly_type"] == "PRICE_MOVE"]
    assert move and move[-1].payload["severity"] == "HIGH"
    assert move[-1].payload["price_change_percent"] <= -4.0
    assert move[-1].payload["analysis_source"] == "offline-policy" and move[-1].payload["interpretation"]
    assert all(a.correlation_id == CORR for a in anomalies)

    # 8-11. the risk agent evaluated the portfolio and published RiskAlert, on the same causal chain
    alerts = publisher.of_type("RiskAlert")
    breach = next(a for a in alerts if a.payload["alert_type"] == "EXPOSURE_LIMIT_BREACH")
    assert breach.payload["strategy_id"] == "STRAT-MR-01" and breach.payload["severity"] == "CRITICAL"
    assert breach.payload["excess_value"] > 0 and breach.correlation_id == CORR
    assert breach.payload["related_anomaly_ids"]

    # 12-16. one incident, an investigation report, a PENDING approval with the ADK run paused on it
    async with db() as s:
        incidents = (await s.execute(select(Incident))).scalars().all()
        assert len(incidents) == 1
        inc = incidents[0]
        assert inc.title == "Critical Market Risk Exposure" and inc.severity == "CRITICAL"
        assert inc.status == "AWAITING_APPROVAL" and inc.investigation and inc.investigation["root_cause"]
        ap = (await s.execute(select(Approval))).scalar_one()
        assert ap.status == "PENDING" and ap.action_type == "PAUSE_STRATEGY" and ap.target_id == "STRAT-MR-01"
        waiting = (await s.execute(select(AgentExecution).where(AgentExecution.adk_run_id == ap.adk_run_id))).scalar_one()
        assert waiting.status == "WAITING_APPROVAL"
    assert coord.runtime.agent.get(ap.adk_run_id).status == "waiting_approval"  # the ADK's own record
    assert publisher.of_type("ApprovalRequested")[0].payload["approval_id"] == ap.id
    async with db() as s:
        assert (await s.get(Strategy, "STRAT-MR-01")).status == "ACTIVE"  # nothing executed without a human

    # 17-19. a human approves; the ADK run resumes; the Action Service validates and executes
    await decide(db, publisher, ap.id, approve=True, reviewer="ops.lead", note="pause it")
    await coord.on_decision(publisher.of_type("ApprovalDecided")[-1])
    queued = publisher.of_type("ActionApproved")
    assert len(queued) == 1
    await ActionService(db, publisher).handle(queued[0])

    # 20-22. the strategy is paused, ActionExecuted published, the incident mitigated
    executed = publisher.of_type("ActionExecuted")
    assert len(executed) == 1 and executed[0].payload["result"]["status_after"] == "PAUSED"
    await coord.on_action_result(executed[0])
    async with db() as s:
        assert (await s.get(Strategy, "STRAT-MR-01")).status == "PAUSED"
        assert (await s.get(Incident, inc.id)).status == "MITIGATED"
        assert (await s.execute(select(Action))).scalar_one().executed_by == "action_service"
        # 23. the audit trail records the whole sequence, in order
        trail = [a.action for a in (await s.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all()]
    for step in ["MARKET_ANOMALY_PUBLISHED", "INCIDENT_CREATED", "RISK_ALERT_PUBLISHED", "INVESTIGATION_STARTED",
                 "INCIDENT_REPORT_GENERATED", "ACTION_PROPOSED", "APPROVAL_REQUESTED", "APPROVAL_APPROVED",
                 "ACTION_QUEUED", "ACTION_EXECUTED", "INCIDENT_MITIGATED"]:
        assert step in trail, step
    assert trail.index("APPROVAL_APPROVED") < trail.index("ACTION_EXECUTED")
    assert coord.runtime.agent.get(ap.adk_run_id).status == "done"

    # duplicates change nothing: the same alert again, the same decision again, the same action again
    assert await coord.correlate(breach) is None
    await coord.on_decision(publisher.of_type("ApprovalDecided")[-1])
    await ActionService(db, publisher).handle(queued[0])
    assert len(publisher.of_type("ActionApproved")) == 1 and len(publisher.of_type("ActionExecuted")) == 1


async def test_rejected_recommendation_executes_nothing(db, settings, publisher):
    _, _, coord = await scenario_until_approval(settings, db, publisher)
    async with db() as s:
        ap = (await s.execute(select(Approval))).scalar_one()
    await decide(db, publisher, ap.id, approve=False, reviewer="risk.manager", note="keep trading")
    await coord.on_decision(publisher.of_type("ApprovalDecided")[-1])
    assert publisher.of_type("ActionApproved") == []
    run = coord.runtime.agent.get(ap.adk_run_id)
    assert run.status == "done" and "rejected" in run.output
    async with db() as s:
        assert (await s.get(Strategy, "STRAT-MR-01")).status == "ACTIVE"
        assert (await s.get(Incident, ap.incident_id)).status == "OPEN"
        assert (await s.execute(select(Action))).first() is None


async def test_the_same_action_is_never_requested_twice(db, settings, publisher):
    _, _, coord = await scenario_until_approval(settings, db, publisher)
    async with db() as s, s.begin():
        inc = (await s.execute(select(Incident))).scalar_one()
        inc.needs_investigation, inc.status = True, "OPEN"  # force a second investigation
    await coord.investigate(inc.id)
    async with db() as s:
        assert len((await s.execute(select(Approval))).scalars().all()) == 1
