"""HTTP API: business rules hold at the API, whatever the frontend does (httpx against the ASGI app, no broker)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.api.ws import Hub
from app.main import create_app
from app.models import Action, Approval, Incident

LEAD, ANALYST = {"X-User": "ops.lead"}, {"X-User": "analyst"}


@pytest.fixture
async def client(db, settings, publisher):
    app = create_app(skip_infra=True)
    app.state.settings, app.state.sessions, app.state.hub, app.state.producer = settings, db, Hub(), publisher
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def pending_approval(db):
    async with db() as s, s.begin():
        s.add(Incident(id="INC-A", title="t", severity="CRITICAL", status="AWAITING_APPROVAL", category="RISK",
                       correlation_id="corr-a", affected_strategy_id="STRAT-MR-01", affected_symbols=[], findings=[]))
        await s.flush()
        s.add(Approval(id="APR-A", incident_id="INC-A", action_type="PAUSE_STRATEGY",
                       action_params={"strategy_id": "STRAT-MR-01"}, target_id="STRAT-MR-01",
                       requesting_agent="incident_coordinator", reason="r", status="PENDING", correlation_id="corr-a",
                       dedupe_key="k", expires_at=datetime.now(UTC) + timedelta(hours=1)))


async def test_read_endpoints(client):
    assert (await client.get("/api/health")).json()["status"] == "ok"
    o = (await client.get("/api/dashboard/overview")).json()
    assert o["simulated"] is True and o["total_strategies"] == 4 and o["llm_mode"] == "offline"
    p = (await client.get("/api/portfolio")).json()
    mr = next(s for s in p["strategies"] if s["id"] == "STRAT-MR-01")
    assert mr["max_exposure"] == 1_000_000 and mr["gross_exposure"] > 0
    assert len((await client.get("/api/market/prices")).json()) == 17
    for path in ["/api/dashboard/metrics", "/api/portfolio/risk", "/api/orders", "/api/agents", "/api/incidents",
                 "/api/approvals", "/api/actions", "/api/events", "/api/events/dead-letters", "/api/audit",
                 "/api/system/consumers", "/api/market/anomalies", "/api/execution/alerts", "/api/users"]:
        assert (await client.get(path)).status_code == 200, path


async def test_writes_need_a_known_user(client):
    r = await client.post("/api/market/simulate/crash", json={"symbol": "RELIANCE"})
    assert r.status_code == 401
    r = await client.post("/api/market/simulate/crash", json={"symbol": "RELIANCE"}, headers={"X-User": "mallory"})
    assert r.status_code == 401


async def test_scenarios_are_published_as_events(client, publisher):
    r = await client.post("/api/market/simulate/crash", json={"symbol": "RELIANCE"}, headers=LEAD)
    assert r.status_code == 202
    [ev] = publisher.of_type("ScenarioRequested")
    assert ev.payload == {"scenario": "crash", "symbol": "RELIANCE", "magnitude": None, "duration_ticks": None,
                          "requested_by": "ops.lead"}
    assert ev.correlation_id == r.json()["correlation_id"]
    assert (await client.post("/api/market/simulate/meteor", headers=LEAD)).status_code == 404
    assert (await client.post("/api/market/simulate/crash", json={"symbol": "AAPL"}, headers=LEAD)).status_code == 422


async def test_approval_rules_at_the_api(client, db, publisher):
    await pending_approval(db)
    r = await client.post("/api/approvals/APR-A/approve", headers=ANALYST)
    assert r.status_code == 403 and r.json()["detail"]["error"] == "forbidden"
    r = await client.post("/api/approvals/APR-A/approve", headers=LEAD, json={"note": "go"})
    assert r.status_code == 200 and r.json()["status"] == "APPROVED" and r.json()["reviewer"] == "ops.lead"
    assert (await client.post("/api/approvals/APR-A/reject", headers=LEAD)).status_code == 409
    assert (await client.post("/api/approvals/NOPE/approve", headers=LEAD)).status_code == 404
    assert publisher.of_type("ApprovalDecided")[0].payload["decision"] == "APPROVED"


async def test_the_frontend_cannot_execute_an_unapproved_action(client, db):
    await pending_approval(db)
    async with db() as s, s.begin():
        s.add(Action(id="ACT-A", approval_id="APR-A", incident_id="INC-A", action_type="PAUSE_STRATEGY",
                     params={"strategy_id": "STRAT-MR-01"}, correlation_id="corr-a"))
    assert (await client.post("/api/actions/ACT-A/execute", headers=ANALYST)).status_code == 403  # role
    r = await client.post("/api/actions/ACT-A/execute", headers=LEAD)  # role ok, approval still PENDING
    assert r.status_code == 403 and r.json()["detail"]["error"] == "not_approved"
    strategies = (await client.get("/api/portfolio")).json()["strategies"]
    assert next(s for s in strategies if s["id"] == "STRAT-MR-01")["status"] == "ACTIVE"


async def test_agent_commands_go_over_the_broker(client, publisher):
    r = await client.post("/api/agents/risk_agent/governance-probe", headers=LEAD)
    assert r.status_code == 202
    [cmd] = publisher.of_type("AgentCommand")
    assert cmd.payload["command"] == "governance_probe" and cmd.payload["agent_id"] == "risk_agent"
    assert (await client.post("/api/agents/action_service/run", headers=LEAD)).status_code == 404
