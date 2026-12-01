"""ADK governance, through the real ADK/deepagents graph: permissions are enforced at the tool boundary, from each
agent's own agent.toml, whatever the model asks for. The 'model' here is a scripted adversary (offline, no API key)."""

from __future__ import annotations

import importlib

import pytest
from sqlalchemy import select

from app.adk.offline_model import call
from app.adk.runtime import AgentRuntime
from app.models import AuditLog, Strategy

WORKERS = [("app.agents.market_agent.worker", "MarketAgentWorker"),
           ("app.agents.risk_agent.worker", "RiskAgentWorker"),
           ("app.agents.execution_agent.worker", "ExecutionAgentWorker"),
           ("app.agents.incident_agent.worker", "IncidentCoordinatorWorker")]


def make(module, cls, settings, db, publisher):
    return getattr(importlib.import_module(module), cls)(settings, db, publisher)


def test_each_agent_is_configured_from_its_own_toml(settings, publisher):
    expected = {
        "market_agent": ({"market:read", "market:write"}, []),
        "risk_agent": ({"portfolio:read", "market:read", "risk:read", "risk:write"}, []),
        "execution_agent": ({"orders:read", "execution:read", "execution:write"}, []),
        "incident_coordinator": ({"incident:read", "incident:write", "portfolio:read", "market:read", "risk:read",
                                  "orders:read", "execution:read", "approval:request"}, ["request_action_approval"]),
    }
    for module, cls in WORKERS:
        w = make(module, cls, settings, None, publisher)
        spec = w.runtime.spec
        perms, approvals = expected[spec.name]
        assert set(spec.permissions) == perms, spec.name
        assert "action:execute" not in spec.permissions and "action:execute" in spec.deny, spec.name
        assert spec.approvals == approvals, spec.name
        assert w.config_path.name == "agent.toml"


@pytest.mark.parametrize("module,cls", WORKERS)
async def test_no_agent_can_execute_a_trading_action(db, settings, publisher, module, cls):
    worker = make(module, cls, settings, db, publisher)
    await worker.runtime.register(name=worker.name, description="")
    probe = worker.probe_runtime()
    outcome = await probe.run('Governance probe\n<facts>\n{"strategy_id": "STRAT-MR-01"}\n</facts>', purpose="governance_probe")
    assert outcome.run.status == "done"
    assert any(d["type"] == "tool.denied" and d["data"]["tool"] == "pause_strategy" for d in outcome.denied)
    assert "Permission denied" in (outcome.run.output or "")
    async with db() as s:
        assert (await s.get(Strategy, "STRAT-MR-01")).status == "ACTIVE"  # nothing happened
        audit = (await s.execute(select(AuditLog).where(AuditLog.action == "TOOL_CALL_DENIED"))).scalars().all()
    assert audit and audit[0].details["tool"] == "pause_strategy"
    assert audit[0].details["reason"].startswith(("agent_denied:action:execute", "agent_lacks:action:execute"))


async def test_a_per_run_deny_narrows_an_agent(db, settings, publisher):
    """ADK `deny` per run: the risk agent may normally publish; with risk:write denied for this run it may not."""
    worker = make("app.agents.risk_agent.worker", "RiskAgentWorker", settings, db, publisher)
    await worker.runtime.register(name=worker.name, description="")

    def policy(conv):
        if not conv.called("publish_risk_alert"):
            return call("publish_risk_alert", alert_id="RSK-NONE", assessment="x" * 30, recommended_mitigation="none")
        return "done"

    rt = AgentRuntime("risk_agent", worker.config_path, worker.tools(), settings=settings, sessions=db,
                      offline_policy=policy, state_suffix="-deny-test", force_offline=True)
    allowed = await rt.run("go", purpose="test")
    assert allowed.denied == [] and "publish_risk_alert" in allowed.tool_results
    narrowed = await rt.run("go", purpose="test", deny=["risk:write"])
    assert [d["data"]["tool"] for d in narrowed.denied if d["type"] == "tool.denied"] == ["publish_risk_alert"]
    assert publisher.events == []  # neither run could publish: the first referred to an unknown alert
