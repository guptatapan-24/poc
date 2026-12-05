"""Pure, deterministic domain logic: no database, no broker, no model."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.events.schemas import ActionType, EventEnvelope, MarketTick, Severity, make_event, max_severity
from app.services.correlation import IncidentView, Signal, assess, find_match
from app.services.market_analytics import AnomalyDetector, pct_change, realized_volatility
from app.services.risk_calc import (PositionView, StrategyLimits, check_limits, compute_strategy_risk, concentration,
                                    drawdown_pct, gross_exposure)
from app.simulator.market import MarketModel
from app.simulator.oms import PositionState, apply_fill


# ---- market analytics ----------------------------------------------------------------------------------------------
def test_pct_change_and_volatility():
    assert pct_change(95, 100) == pytest.approx(-5.0)
    assert realized_volatility([100, 100, 100, 100]) == 0.0
    assert realized_volatility([100, 101, 99, 102]) > 0


def feed(detector, prices, volumes=None, start=0.0):
    findings = []
    for i, p in enumerate(prices):
        v = volumes[i] if volumes else 1000
        f = detector.observe("RELIANCE", start + i, p, v)
        if f:
            findings.append(f)
    return findings


def test_no_anomaly_in_a_quiet_market():
    d = AnomalyDetector(600, 120)
    assert feed(d, [1285 + (i % 3) * 0.5 for i in range(200)]) == []


def test_five_percent_drop_within_ten_minutes_is_high():
    d = AnomalyDetector(600, 120)
    prices = [1285.0] * 60 + [1285 * (1 - 0.0065 * k) for k in range(1, 9)]  # -5.2 % over 8 ticks
    findings = feed(d, prices)
    assert findings, "a 5 % drop must be detected"
    last = findings[-1]
    assert last.anomaly_type == "PRICE_MOVE"
    assert last.severity == Severity.HIGH
    assert -5.2 <= last.price_change_percent <= -4.0  # reported once, when the move crossed the HIGH threshold
    assert "downward" in last.description
    # the measurement itself keeps tracking the full move
    assert d.evaluate("RELIANCE").price_change_percent == pytest.approx(-5.2, abs=0.05)


def test_volume_spike_detected_without_a_price_move():
    d = AnomalyDetector(600, 120)
    findings = feed(d, [500.0] * 50, [1000] * 47 + [9000, 9000, 9000])
    assert findings and findings[-1].anomaly_type == "VOLUME_SPIKE"
    assert findings[-1].severity == Severity.HIGH


def test_ongoing_condition_reported_once_then_only_on_escalation():
    d = AnomalyDetector(600, cooldown_seconds=5)
    prices = [100.0] * 40 + [96.9] + [96.9] * 30  # -3.1 % then flat for 30 s, well past the cooldown
    findings = feed(d, prices)
    assert len(findings) == 1 and findings[0].severity == Severity.MEDIUM
    more = feed(d, [95.0, 94.5], start=200)  # worsens to -5.5 %: escalates to HIGH
    assert len(more) == 1 and more[0].severity == Severity.HIGH


def test_detector_remembers_after_restart():
    d = AnomalyDetector(600, 120)
    d.remember("RELIANCE", 50.0, Severity.HIGH, "PRICE_MOVE", -5.0)
    assert feed(d, [100.0] * 40 + [95.0], start=10) == []


# ---- risk ----------------------------------------------------------------------------------------------------------
def test_exposure_breach_from_the_spec_example():
    """Max exposure INR 10,00,000, actual INR 12,00,000 -> excess INR 2,00,000 (20 %) -> CRITICAL."""
    positions = [PositionView("RELIANCE", 1000, 1150.0, 1200.0)]
    risk = compute_strategy_risk(1_500_000, positions, None, 1_000_000)
    assert risk.gross_exposure == 1_200_000
    breaches = check_limits(risk, StrategyLimits(1_000_000, 100, 100))
    exp = next(b for b in breaches if b.alert_type == "EXPOSURE_LIMIT_BREACH")
    assert exp.excess_value == 200_000
    assert exp.excess_percent == 20.0
    assert exp.severity == Severity.CRITICAL


def test_exposure_warning_near_the_limit_and_none_below():
    near = compute_strategy_risk(1e6, [PositionView("A", 960, 100, 100)], None, 100_000)
    assert [b.alert_type for b in check_limits(near, StrategyLimits(100_000, 100, 100))] == ["EXPOSURE_WARNING"]
    low = compute_strategy_risk(1e6, [PositionView("A", 500, 100, 100)], None, 100_000)
    assert check_limits(low, StrategyLimits(100_000, 100, 100)) == []


def test_pnl_drawdown_and_concentration():
    positions = [PositionView("A", 100, 10.0, 12.0, realized_pnl=50), PositionView("B", 10, 100.0, 90.0)]
    assert gross_exposure(positions) == 1200 + 900
    risk = compute_strategy_risk(10_000, positions, peak_equity=10_500, max_exposure=5_000)
    assert risk.unrealized_pnl == 200 - 100
    assert risk.equity == 10_000 + 50 + 100
    assert risk.drawdown_pct == pytest.approx((10_500 - 10_150) / 10_500 * 100, abs=1e-3)
    pct, top = concentration(positions)
    assert top == "A" and pct == pytest.approx(1200 / 2100 * 100)
    assert drawdown_pct(90, 100) == pytest.approx(10.0)
    assert drawdown_pct(110, 100) == 0.0


def test_drawdown_breach_severity_grows_with_the_ratio():
    risk = compute_strategy_risk(100_000, [PositionView("A", 100, 100, 95)], 100_000, 1e9)  # equity 99,500: 0.5 %
    assert not [b for b in check_limits(risk, StrategyLimits(1e9, 1.0, 100)) if b.alert_type == "DRAWDOWN_BREACH"]
    breach = next(b for b in check_limits(risk, StrategyLimits(1e9, 0.25, 100)) if b.alert_type == "DRAWDOWN_BREACH")
    assert breach.severity == Severity.CRITICAL  # 0.5 / 0.25 = 2x the limit


# ---- correlation ---------------------------------------------------------------------------------------------------
NOW = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)


def sig(kind, alert_type, severity, **kw):
    base = dict(alert_id=f"{kind}-1", event_id=f"evt-{kind}-{alert_type}", correlation_id="corr-x", ts=NOW, summary="s")
    base.update(kw)
    return Signal(kind=kind, alert_type=alert_type, severity=severity, **base)


def test_market_and_risk_correlate_into_critical_market_risk_exposure():
    signals = [sig("MARKET_ANOMALY", "PRICE_MOVE", "HIGH", symbols=["RELIANCE"]),
               sig("RISK", "EXPOSURE_LIMIT_BREACH", "MEDIUM", symbols=["RELIANCE", "ITC"], strategy_id="STRAT-MR-01")]
    a = assess(signals, {"STRAT-MR-01": "Large-Cap Mean Reversion"})
    assert a.title == "Critical Market Risk Exposure"
    assert a.severity == Severity.CRITICAL and a.category == "MARKET_RISK"
    assert a.recommendation and a.recommendation.action_type == ActionType.PAUSE_STRATEGY
    assert a.recommendation.target_id == "STRAT-MR-01"
    assert any("Compound risk" in f for f in a.findings)


def test_market_anomaly_alone_recommends_nothing():
    a = assess([sig("MARKET_ANOMALY", "PRICE_MOVE", "MEDIUM", symbols=["TCS"])])
    assert a.category == "MARKET" and a.recommendation is None and not a.needs_investigation


def test_delayed_order_recommends_cancel_unless_already_terminal():
    s = sig("EXECUTION", "ORDER_EXECUTION_DELAYED", "MEDIUM", order_id="ORD-1", strategy_id="S", data={"delay_seconds": 90})
    assert assess([s]).recommendation.action_type == ActionType.CANCEL_ORDER
    assert assess([s], terminal_orders={"ORD-1"}).recommendation is None


def test_matching_rules():
    open_mr = IncidentView("INC-1", "OPEN", "MARKET_RISK", "corr-other", "STRAT-MR-01", ["RELIANCE"], NOW)
    gateway = IncidentView("INC-2", "OPEN", "EXECUTION", "corr-gw", None, [], NOW)
    old = IncidentView("INC-3", "OPEN", "MARKET", "corr-x", None, ["TCS"], NOW - timedelta(hours=2))
    risk = sig("RISK", "DRAWDOWN_BREACH", "HIGH", symbols=["RELIANCE"], strategy_id="STRAT-MR-01", correlation_id="c9")
    assert find_match(risk, [open_mr, gateway, old], 600).id == "INC-1"  # same strategy
    market = sig("MARKET_ANOMALY", "PRICE_MOVE", "HIGH", symbols=["RELIANCE"], correlation_id="c8")
    assert find_match(market, [open_mr], 600).id == "INC-1"  # overlapping symbol
    delayed = sig("EXECUTION", "ORDER_EXECUTION_DELAYED", "MEDIUM", strategy_id="STRAT-BNK-03", correlation_id="c7")
    assert find_match(delayed, [open_mr, gateway], 600).id == "INC-2"  # the venue incident absorbs it
    assert find_match(sig("MARKET_ANOMALY", "PRICE_MOVE", "LOW", symbols=["TCS"]), [old], 600) is None  # too old
    resolved = IncidentView("INC-4", "RESOLVED", "MARKET_RISK", "corr-x", "STRAT-MR-01", ["RELIANCE"], NOW)
    assert find_match(risk, [resolved], 600) is None


def test_max_severity():
    assert max_severity("LOW", "CRITICAL", "MEDIUM") == Severity.CRITICAL


# ---- events --------------------------------------------------------------------------------------------------------
def test_event_envelope_contract():
    e = make_event("MarketTick", MarketTick(symbol="TCS", price=1.0, volume=1, bid=1.0, ask=1.0, prev_close=1.0),
                   source="test")
    assert e.topic == "market-events" and e.event_id.startswith("evt-") and e.correlation_id
    again = EventEnvelope.model_validate_json(e.model_dump_json())
    assert again == e and again.typed().symbol == "TCS"
    with pytest.raises(ValidationError):
        EventEnvelope(event_type="NoSuchEvent", source="x", correlation_id="c", payload={})
    with pytest.raises(ValidationError):  # never publish an invalid payload
        make_event("MarketTick", {"symbol": "TCS", "price": -1}, source="test")
    child = make_event("ScenarioRequested", {"scenario": "crash"}, source="t", causation=e)
    assert child.correlation_id == e.correlation_id and child.causation_id == e.event_id


# ---- simulator -----------------------------------------------------------------------------------------------------
def test_simulator_is_reproducible_with_a_seed():
    ref = {"RELIANCE": (1285.0, 9000), "TCS": (3450.0, 3000)}
    a, b = MarketModel(ref, seed=7), MarketModel(ref, seed=7)
    assert [[(t.symbol, t.price, t.volume) for t in a.step()] for _ in range(50)] == \
           [[(t.symbol, t.price, t.volume) for t in b.step()] for _ in range(50)]


def test_crash_scenario_moves_the_price_by_its_magnitude():
    m = MarketModel({"RELIANCE": (1000.0, 1000)}, seed=1)
    corr = m.apply("crash", "RELIANCE", magnitude=5.5, duration=8, correlation_id="scn-1")
    ticks = [m.step()[0] for _ in range(8)]
    assert corr == "scn-1" and all(t.correlation_id == "scn-1" and t.scenario == "crash" for t in ticks)
    assert pct_change(ticks[-1].price, 1000.0) == pytest.approx(-5.5, abs=1.0)
    assert m.step()[0].scenario == "normal"


def test_position_accounting():
    p = apply_fill(PositionState(100, Decimal("10"), Decimal("0")), "BUY", 100, Decimal("12"))
    assert p.quantity == 200 and p.avg_price == Decimal("11.0000")
    p = apply_fill(p, "SELL", 50, Decimal("15"))
    assert p.quantity == 150 and p.realized_pnl == Decimal("200.00") and p.avg_price == Decimal("11.0000")


# ---- LLM configuration helpers --------------------------------------------------------------------------------------
def test_agent_model_override_adds_the_tier_provider(monkeypatch):
    from pathlib import Path

    from app.adk.runtime import agent_model_override

    toml = Path(__file__).parents[1] / "app" / "agents" / "rebalancer_agent" / "agent.toml"
    monkeypatch.setenv("ADK_MODEL_MID", "openai:openai/gpt-oss-20b")
    monkeypatch.delenv("AGENT_MODEL_REBALANCER_AGENT", raising=False)
    assert agent_model_override("rebalancer_agent", toml) is None
    monkeypatch.setenv("AGENT_MODEL_REBALANCER_AGENT", "llama-3.3-70b-versatile")
    assert agent_model_override("rebalancer_agent", toml) == "openai:llama-3.3-70b-versatile"
    monkeypatch.setenv("AGENT_MODEL_REBALANCER_AGENT", "anthropic:some-model")
    assert agent_model_override("rebalancer_agent", toml) == "anthropic:some-model"


def test_fallback_keeps_text_the_llm_already_wrote():
    from types import SimpleNamespace

    from app.agents.rebalancer_agent.tools import keep_llm_text

    fallback = SimpleNamespace(analysis_source="offline-policy (llm fallback)")
    live = SimpleNamespace(analysis_source="llm:openai/gpt-oss-20b")
    assert keep_llm_text(fallback, "llm:openai/gpt-oss-20b") is True
    assert keep_llm_text(fallback, None) is False
    assert keep_llm_text(fallback, "offline-policy") is False
    assert keep_llm_text(live, "llm:openai/gpt-oss-20b") is False
