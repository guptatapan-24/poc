"""Compliance Agent and Portfolio Rebalancer: deterministic rules, then the real ADK agents end to end (offline policy)."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.agents.compliance_agent.worker import ComplianceAgentWorker
from app.agents.rebalancer_agent.worker import MODEL_PORTFOLIO, RebalancerAgentWorker
from app.approvals.service import ApprovalError, decide
from app.database.seed import COMPLIANCE_DEFAULTS
from app.events.schemas import OrderEventPayload, StrategyActivationRequestedPayload, make_event
from app.models import (Action, Approval, ComplianceReview, Instrument, Order, Position, RebalancePlan, RebalanceRun,
                        RestrictedSecurity, Strategy)
from app.services.action_worker import ActionService
from app.services.compliance_rules import check_activation, check_execution, check_order, failed, outcome
from app.services.rebalance import HoldingView, build_targets, plan_trades
from app.services.viability import InstrumentView, score_universe
from app.simulator.oms import TradingEngine

S = COMPLIANCE_DEFAULTS


# ---- rules (pure) --------------------------------------------------------------------------------------------------
def order(**kw):
    base = dict(symbol="SBIN", side="BUY", quantity=10, price=790.0, order_type="LMT", strategy_status="ACTIVE",
                position_qty=100, position_limit_value=1_500_000, restricted_reason=None, orders_last_minute=1,
                kill_switch_engaged=False, settings=S)
    return check_order(**{**base, **kw})


def test_a_clean_order_passes():
    assert outcome(order()) == "PASSED"


@pytest.mark.parametrize("kw,expected,rule", [
    ({"restricted_reason": "corporate action"}, "HELD", "RESTRICTED_LIST"),
    ({"order_type": "MKT"}, "HELD", "ORDER_TYPE"),
    ({"orders_last_minute": 50}, "HELD", "ORDER_RATE"),
    ({"position_qty": 1900}, "HELD", "POSITION_LIMIT"),
    ({"settings": {**S, "pretrade_risk_enabled": False}}, "REJECTED", "PRETRADE_RISK_ENABLED"),
    ({"kill_switch_engaged": True}, "REJECTED", "KILL_SWITCH_CLEAR"),
])
def test_order_rules(kw, expected, rule):
    results = order(**kw)
    assert outcome(results) == expected and rule in failed(results)


def test_a_sell_never_breaches_a_position_limit():
    assert outcome(order(side="SELL", position_qty=5000)) == "PASSED"


def activation(**kw):
    base = dict(strategy_id="STRAT-MR-01", kind="mean_reversion", capital=1_500_000, max_exposure=1_000_000,
                max_drawdown_pct=2.5, max_concentration_pct=95, mode="PAPER", profile="Moderate", settings=S)
    return check_activation(**{**base, **kw})


def test_activation_rules():
    assert outcome(activation()) == "PASSED"
    held = activation(max_exposure=1_500_000)  # 100% of capital > the Moderate band's 90%
    assert outcome(held) == "HELD" and failed(held) == ["PARAM_EXPOSURE_BAND"]
    live = activation(mode="LIVE")  # gate off, not registered: hard, no sign-off possible
    assert outcome(live) == "REJECTED" and {"LIVE_GATE", "ALGO_REGISTRATION"} <= set(failed(live))
    unsuitable = activation(profile="Conservative")
    assert "SUITABILITY" in failed(unsuitable)


def test_surveillance_flags_a_fill_beyond_the_limit():
    assert not failed(check_execution(side="BUY", fill_price=100.0, limit_price=100.2, settings=S))
    assert {"LIMIT_RESPECTED", "SLIPPAGE"} <= set(failed(check_execution(side="BUY", fill_price=101.0,
                                                                          limit_price=100.2, settings=S)))


# ---- viability and the planner (pure) ------------------------------------------------------------------------------
def view(sym, sector, pe, roe, de, g, ret=0.0, vol=0.001, price=100.0):
    return InstrumentView(sym, sym, sector, price, pe, roe, de, g, 1.0, ret, vol, 0.0)


UNIVERSE = [view("GOOD1", "IT", 20, 30, 0.1, 15), view("GOOD2", "Banking", 15, 18, None, 17),
            view("GOOD3", "Banking", 14, 18, None, 16), view("GOOD4", "Auto", 22, 20, 0.0, 15),
            view("WEAK1", "IT", 40, 8, 0.5, -9), view("MID1", "Power", 25, 13, 1.0, 8)]


def test_viability_bands_and_picks():
    v = {x.symbol: x for x in score_universe(UNIVERSE, restricted={"GOOD4"})}
    assert v["WEAK1"].band == "WEAK" and "earnings shrinking" in v["WEAK1"].notes[0]
    assert v["GOOD1"].band == "STRONG" and v["GOOD4"].restricted
    targets, exits, picks = build_targets(score_universe(UNIVERSE, {"GOOD4"}),
                                          [HoldingView("WEAK1", 100, 100, 100), HoldingView("MID1", 100, 100, 100)])
    assert [e["symbol"] for e in exits] == ["WEAK1"]
    syms = [p["symbol"] for p in picks]
    assert "GOOD4" not in syms  # restricted names are never picked
    assert abs(sum(t["weight"] for t in targets) - 1) < 1e-6
    cap = max(0.2, 1 / len(targets))  # the 20% cap widens to 1/n when there are fewer than five names
    assert max(t["weight"] for t in targets) <= cap + 1e-9


def test_planner_rules():
    holdings = [HoldingView("WEAK1", 1000, 100, 100), HoldingView("MID1", 1000, 100, 100)]
    targets = [{"symbol": "MID1", "weight": 0.5, "score": 60, "reason": "kept"},
               {"symbol": "GOOD1", "weight": 0.5, "score": 70, "reason": "pick"}]
    trades, suppressed, m = plan_trades(nav=1_000_000, cash=800_000, max_exposure=1_000_000, holdings=holdings,
                                        targets=targets, prices={"WEAK1": 100, "MID1": 100, "GOOD1": 100},
                                        restricted=set())
    sides = [t["side"] for t in trades]
    assert sides == sorted(sides, key=lambda x: x != "SELL")  # sells first
    assert any(t["symbol"] == "WEAK1" and t["side"] == "SELL" and t["quantity"] == 1000 for t in trades)  # exit
    assert m["turnover_pct"] <= 25.0 + 1e-6  # one-sided turnover cap
    assert m["cash_after_est"] >= 0.02 * 1_000_000 - 1  # the 2% cash buffer holds
    # a holding already at target is suppressed by the drift band
    t2, s2, _ = plan_trades(nav=1_000_000, cash=500_000, max_exposure=1_000_000,
                            holdings=[HoldingView("MID1", 4900, 100, 100)],
                            targets=[{"symbol": "MID1", "weight": 0.5, "score": 60, "reason": "kept"}],
                            prices={"MID1": 100}, restricted=set())
    assert not t2 and s2[0]["reason"] == "DRIFT_BELOW_BAND"


# ---- the Compliance Agent, end to end ------------------------------------------------------------------------------
async def new_order(db, symbol="SBIN", strategy="STRAT-BNK-03", qty=10):
    async with db() as s, s.begin():
        o = Order(id=f"ORD-T{random.randint(0, 10**8)}", strategy_id=strategy, symbol=symbol, side="BUY", quantity=qty,
                  filled_quantity=0, limit_price=Decimal("790.00"), status="NEW", compliance_status="PENDING",
                  order_type="LMT", submitted_at=datetime.now(UTC), updated_at=datetime.now(UTC))
        s.add(o)
    return make_event("OrderSubmitted", OrderEventPayload(
        order_id=o.id, strategy_id=strategy, symbol=symbol, side="BUY", quantity=qty, filled_quantity=0,
        remaining_quantity=qty, limit_price=790.0, status="NEW"), source="test", correlation_id="corr-cmp")


async def compliance(settings, db, publisher):
    w = ComplianceAgentWorker(settings, db, publisher)
    await w.runtime.register(name=w.name, description="", authority=w.authority)
    return w


async def test_a_clean_order_is_cleared(db, settings, publisher):
    w = await compliance(settings, db, publisher)
    ev = await new_order(db)
    await w.handle(ev)
    async with db() as s:
        assert (await s.get(Order, ev.payload["order_id"])).compliance_status == "CLEARED"


async def test_restricted_order_is_held_then_signed_off_by_the_officer_only(db, settings, publisher):
    w = await compliance(settings, db, publisher)
    async with db() as s, s.begin():
        s.add(RestrictedSecurity(symbol="SBIN", reason="corporate action", added_by="compliance.officer"))
    ev = await new_order(db)
    await w.handle(ev)
    oid = ev.payload["order_id"]
    async with db() as s:
        o = await s.get(Order, oid)
        ap = (await s.execute(select(Approval).where(Approval.kind == "COMPLIANCE_SIGNOFF"))).scalar_one()
        review = await s.get(ComplianceReview, ap.subject_id)
    assert o.compliance_status == "HELD" and o.status == "NEW"
    assert ap.status == "PENDING" and ap.required_role == "compliance_officer"
    assert review.decision_note and review.decision_note["suggested_outcome"] == "REJECT"  # drafted by the agent
    assert w.runtime.get_run(ap.adk_run_id).status == "waiting_approval"  # native ADK interrupt
    with pytest.raises(ApprovalError) as e:  # separation of duties: a PM cannot sign off compliance
        await decide(db, publisher, ap.id, approve=True, reviewer="ops.lead")
    assert e.value.status == 403
    await decide(db, publisher, ap.id, approve=True, reviewer="compliance.officer", note="cleared with legal")
    await w.on_decision(publisher.of_type("ApprovalDecided")[-1])
    async with db() as s:
        assert (await s.get(Order, oid)).compliance_status == "CLEARED"
        r = await s.get(ComplianceReview, review.id)
    assert r.status == "OVERRIDDEN" and r.officer == "compliance.officer" and r.officer_reason == "cleared with legal"


async def test_a_rejected_sign_off_rejects_the_order(db, settings, publisher):
    w = await compliance(settings, db, publisher)
    async with db() as s, s.begin():
        s.add(RestrictedSecurity(symbol="SBIN", reason="corporate action", added_by="compliance.officer"))
    ev = await new_order(db)
    await w.handle(ev)
    async with db() as s:
        ap = (await s.execute(select(Approval).where(Approval.kind == "COMPLIANCE_SIGNOFF"))).scalar_one()
    await decide(db, publisher, ap.id, approve=False, reviewer="compliance.officer", note="no")
    await w.on_decision(publisher.of_type("ApprovalDecided")[-1])
    async with db() as s:
        o = await s.get(Order, ev.payload["order_id"])
    assert o.status == "REJECTED" and o.reject_reason == "COMPLIANCE:RESTRICTED_LIST"
    assert publisher.of_type("ComplianceRejected")


async def activation_request(db, strategy_id, params, requested_by="ops.lead"):
    async with db() as s, s.begin():
        ap = Approval(id=f"APR-T{random.randint(0, 10**8)}", kind="STRATEGY_ACTIVATION", subject_type="STRATEGY",
                      subject_id=strategy_id, action_type="ACTIVATE_STRATEGY", action_params=params,
                      target_id=strategy_id, requesting_agent=f"human:{requested_by}", reason="test", status="APPROVED",
                      reviewer=requested_by, decided_at=datetime.now(UTC), correlation_id="corr-act",
                      dedupe_key=f"act:{random.random()}")
        s.add(ap)
        await s.flush()
        act = Action(id=f"ACT-T{random.randint(0, 10**8)}", approval_id=ap.id, action_type="ACTIVATE_STRATEGY",
                     params=params, status="AWAITING_COMPLIANCE", correlation_id="corr-act")
        s.add(act)
    return make_event("StrategyActivationRequested", StrategyActivationRequestedPayload(
        strategy_id=strategy_id, approval_id=ap.id, action_id=act.id, requested_by=requested_by,
        mode=params.get("mode", "PAPER"), params={k: v for k, v in params.items() if isinstance(v, (int, float))}),
        source="test", correlation_id="corr-act"), act.id


async def test_activation_held_then_overridden_then_executed(db, settings, publisher):
    w = await compliance(settings, db, publisher)
    ev, action_id = await activation_request(db, "STRAT-MR-01", {"strategy_id": "STRAT-MR-01", "mode": "PAPER",
                                                                 "max_exposure": 1_500_000})
    await w.handle(ev)
    async with db() as s:
        ap = (await s.execute(select(Approval).where(Approval.kind == "COMPLIANCE_SIGNOFF"))).scalar_one()
    await decide(db, publisher, ap.id, approve=True, reviewer="compliance.officer", note="temporary raise")
    await w.on_decision(publisher.of_type("ApprovalDecided")[-1])
    cleared = [e for e in publisher.of_type("ComplianceCleared") if e.payload.get("action_id") == action_id]
    assert cleared
    await ActionService(db, publisher).handle(cleared[0])
    async with db() as s:
        strat = await s.get(Strategy, "STRAT-MR-01")
        act = await s.get(Action, action_id)
    assert act.status == "EXECUTED" and float(strat.max_exposure) == 1_500_000


async def test_live_activation_is_rejected_without_sign_off(db, settings, publisher):
    w = await compliance(settings, db, publisher)
    ev, action_id = await activation_request(db, "STRAT-BNK-03", {"strategy_id": "STRAT-BNK-03", "mode": "LIVE"})
    await w.handle(ev)
    async with db() as s:
        act = await s.get(Action, action_id)
        signoffs = (await s.execute(select(Approval).where(Approval.kind == "COMPLIANCE_SIGNOFF"))).scalars().all()
    assert act.status == "BLOCKED" and not signoffs


async def test_activation_without_clearance_is_refused_by_the_action_service(db, settings, publisher):
    _, action_id = await activation_request(db, "STRAT-MR-01", {"strategy_id": "STRAT-MR-01", "mode": "PAPER"})
    from app.services.actions import execute_action
    with pytest.raises(ApprovalError) as e:
        await execute_action(db, publisher, action_id, executor="test")
    assert e.value.code == "compliance_not_cleared"


# ---- the Portfolio Rebalancer, end to end ---------------------------------------------------------------------------
class SteadyRng(random.Random):
    """The venue's dice, fixed: no rejections, full fills, no stuck orders."""

    def random(self) -> float:
        return 0.5


async def test_rebalance_review_approval_and_phased_run(db, settings, publisher):
    w = RebalancerAgentWorker(settings, db, publisher)
    await w.runtime.register(name=w.name, description="", authority=w.authority)
    plan_id = await w.review("test")
    async with db() as s:
        plan = await s.get(RebalancePlan, plan_id)
        ap = (await s.execute(select(Approval).where(Approval.kind == "REBALANCE"))).scalar_one()
    assert plan.status == "PROPOSED" and plan.explanation and plan.analysis_source == "offline-policy"
    exits = {e["symbol"] for e in plan.metrics["exits"]}
    assert {"WIPRO", "ASIANPAINT"} <= exits  # weak simulated fundamentals
    assert plan.picks and all(p["band"] == "STRONG" for p in plan.picks)
    assert ap.status == "PENDING" and ap.required_role == "risk_manager"
    assert w.runtime.get_run(ap.adk_run_id).status == "waiting_approval"
    assert await w.review("again") is None  # one open plan at a time

    await decide(db, publisher, ap.id, approve=True, reviewer="ops.lead")
    await w.on_decision(publisher.of_type("ApprovalDecided")[-1])
    queued = publisher.of_type("ActionApproved")
    assert len(queued) == 1
    await ActionService(db, publisher).handle(queued[0])

    engine = TradingEngine(db, publisher, compliance_gate=False, phase_timeout_ticks=20)
    engine.rng = SteadyRng()
    async with db() as s:
        prices = {i.symbol: float(i.last_price) for i in (await s.execute(select(Instrument))).scalars().all()}
    for _ in range(12):
        await engine.on_tick(prices, {})
    async with db() as s:
        run = (await s.execute(select(RebalanceRun))).scalar_one()
        held = dict((await s.execute(select(Position.symbol, Position.quantity)
                                     .where(Position.strategy_id == MODEL_PORTFOLIO))).all())
        orders = (await s.execute(select(Order).where(Order.rebalance_run_id == run.id))).scalars().all()
    assert run.status == "COMPLETE" and run.sell_fill_ratio >= 0.95 and run.buy_fill_ratio >= 0.95
    assert held.get("WIPRO", 0) == 0 and held.get("ASIANPAINT", 0) == 0
    first_buy = min((o.submitted_at for o in orders if o.side == "BUY"), default=None)
    last_sell = max((o.submitted_at for o in orders if o.side == "SELL"), default=None)
    assert first_buy is None or last_sell is None or first_buy > last_sell  # sells before buys
    events = [e.payload["status"] for e in publisher.of_type("RebalanceRunUpdated")]
    assert events[-1] == "COMPLETE"


async def test_each_fill_of_an_order_gets_its_own_surveillance_review(db, settings, publisher):
    """Regression: a partial fill and the final fill of one order are two findings, not a duplicate."""
    w = await compliance(settings, db, publisher)
    for fill in (4, 6):
        ev = make_event("OrderPartiallyFilled" if fill == 4 else "OrderFilled", OrderEventPayload(
            order_id="ORD-SPLIT", strategy_id="STRAT-BNK-03", symbol="SBIN", side="BUY", quantity=10,
            filled_quantity=fill if fill == 4 else 10, remaining_quantity=6 if fill == 4 else 0, limit_price=100.0,
            status="FILLED", fill_quantity=fill, fill_price=101.5), source="test", correlation_id="corr-split")
        assert await w.handle(ev) is None
    async with db() as s:
        flagged = (await s.execute(select(ComplianceReview).where(ComplianceReview.status == "FLAGGED"))).scalars().all()
    assert len(flagged) == 2 and all(r.subject_id.startswith("ORD-SPLIT/") for r in flagged)
