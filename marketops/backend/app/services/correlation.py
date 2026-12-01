"""Deterministic incident correlation and policy. The coordinator's LLM explains and investigates; the decision of
which alerts belong together, how severe the incident is and which action the policy allows is made here.

Matching (first hit wins), among incidents that are open (or MITIGATED) and saw an alert within the window:
  1. the same correlation id (one causal chain, e.g. one crash scenario),
  2. the same affected strategy,
  3. an overlapping symbol (market/risk incidents only).
Execution signals only join execution incidents: a venue problem and a market move are different investigations.
An open venue-level (gateway) incident absorbs every execution signal: delayed orders are its symptoms.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.events.schemas import SEVERITY_RANK, ActionType, Severity, max_severity

OPEN_STATUSES = ("OPEN", "INVESTIGATING", "AWAITING_APPROVAL")
#: a recently mitigated incident still absorbs follow-up alerts (post-mitigation context), instead of a duplicate
MATCHABLE_STATUSES = (*OPEN_STATUSES, "MITIGATED")
RISK_ACTION_TYPES = {"EXPOSURE_LIMIT_BREACH", "DRAWDOWN_BREACH"}


@dataclass
class Signal:
    kind: str                 # MARKET_ANOMALY, RISK, EXECUTION
    alert_id: str
    event_id: str
    alert_type: str
    severity: str
    correlation_id: str
    ts: datetime
    summary: str
    symbols: list[str] = field(default_factory=list)
    strategy_id: str | None = None
    order_id: str | None = None
    data: dict = field(default_factory=dict)


@dataclass
class IncidentView:
    id: str
    status: str
    category: str
    correlation_id: str
    strategy_id: str | None
    symbols: list[str]
    last_alert_at: datetime


@dataclass
class Recommendation:
    action_type: ActionType
    target_id: str
    params: dict
    rationale: str


@dataclass
class Assessment:
    category: str
    title: str
    severity: Severity
    findings: list[str]
    recommendation: Recommendation | None
    strategy_id: str | None
    symbols: list[str]

    @property
    def needs_investigation(self) -> bool:
        return self.recommendation is not None or SEVERITY_RANK[self.severity] >= SEVERITY_RANK[Severity.HIGH]


def family(kind: str) -> str:
    return "EXECUTION" if kind == "EXECUTION" else "MARKET_RISK"


def find_match(signal: Signal, incidents: list[IncidentView], window_seconds: int) -> IncidentView | None:
    live = [i for i in incidents if i.status in MATCHABLE_STATUSES
            and signal.ts - i.last_alert_at <= timedelta(seconds=window_seconds)
            and (i.category == "EXECUTION") == (family(signal.kind) == "EXECUTION")]
    for i in live:
        if i.correlation_id == signal.correlation_id:
            return i
    if signal.kind == "EXECUTION":  # an open venue-level incident absorbs its symptoms (delayed orders)
        for i in live:
            if i.category == "EXECUTION" and i.strategy_id is None:
                return i
    if signal.strategy_id:
        for i in live:
            if i.strategy_id == signal.strategy_id:
                return i
    if family(signal.kind) == "MARKET_RISK" and signal.symbols:
        for i in live:
            if set(i.symbols) & set(signal.symbols):
                return i
    return None


def assess(signals: list[Signal], strategy_names: dict[str, str] | None = None,
           terminal_orders: set[str] | None = None) -> Assessment:
    """The incident as a whole, from all its alerts."""
    names = strategy_names or {}
    terminal_orders = terminal_orders or set()
    market = [s for s in signals if s.kind == "MARKET_ANOMALY"]
    risk = [s for s in signals if s.kind == "RISK"]
    execution = [s for s in signals if s.kind == "EXECUTION"]
    symbols = sorted({sym for s in signals for sym in s.symbols})
    strategy = next((s.strategy_id for s in risk if s.strategy_id), None) or next(
        (s.strategy_id for s in execution if s.strategy_id), None)
    severity = max_severity(*(s.severity for s in signals))
    findings = [f"[{s.kind.replace('_', ' ').title()}] {s.summary}" for s in signals]
    rec: Recommendation | None = None
    breaches = [s for s in risk if s.alert_type in RISK_ACTION_TYPES]

    if execution and not market and not risk:
        gateway = [s for s in execution if s.alert_type == "GATEWAY_DEGRADED"]
        category = "EXECUTION"
        if gateway:
            strategy = None
            title = "Trading Gateway Degradation"
            if severity == Severity.CRITICAL:
                rec = Recommendation(ActionType.EMERGENCY_STOP, "ALL", {},
                                     "The simulated gateway is rejecting or not working orders across strategies; halt "
                                     "all strategies and cancel working orders until the venue recovers.")
        else:
            delayed = [s for s in execution if s.order_id and s.order_id not in terminal_orders
                       and s.alert_type in ("ORDER_EXECUTION_DELAYED", "PARTIAL_FILL_STALLED")]
            title = f"Delayed Order Execution{f' - {names.get(strategy, strategy)}' if strategy else ''}"
            if delayed:
                worst = max(delayed, key=lambda s: s.data.get("delay_seconds") or 0)
                rec = Recommendation(ActionType.CANCEL_ORDER, worst.order_id or "", {"order_id": worst.order_id},
                                     f"Order {worst.order_id} has been working for "
                                     f"{worst.data.get('delay_seconds', 0):.0f}s without completing; cancel it and let "
                                     "the strategy re-submit at the current price.")
        return Assessment(category, title, severity, findings, rec, strategy, symbols)

    if market and breaches:
        category, title = "MARKET_RISK", "Critical Market Risk Exposure"
        if max_severity(*(s.severity for s in market)) in (Severity.HIGH, Severity.CRITICAL) or \
                max_severity(*(s.severity for s in breaches)) in (Severity.HIGH, Severity.CRITICAL):
            severity = Severity.CRITICAL
        else:
            severity = max_severity(severity, Severity.HIGH)
        findings.append(f"Compound risk: an abnormal move in {', '.join(sorted({x for s in market for x in s.symbols}))} "
                        f"coincides with a limit breach in {names.get(strategy, strategy)}.")
    elif risk:
        category = "RISK"
        title = f"Strategy Risk Limit Breach - {names.get(strategy, strategy)}"
    else:
        category = "MARKET"
        title = f"Abnormal Market Movement - {', '.join(symbols)}"

    if breaches and strategy and SEVERITY_RANK[severity] >= SEVERITY_RANK[Severity.HIGH]:
        rec = Recommendation(ActionType.PAUSE_STRATEGY, strategy, {"strategy_id": strategy},
                             f"Pause {names.get(strategy, strategy)} so it adds no further exposure while its open "
                             "orders and positions are reviewed.")
    return Assessment(category, title, severity, findings, rec, strategy, symbols)
