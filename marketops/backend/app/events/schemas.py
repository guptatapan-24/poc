"""Event contracts. Every event is an `EventEnvelope` whose `payload` validates against the model for its `event_type`.

Design for at-least-once delivery: `event_id` is the idempotency key, `correlation_id` ties a whole causal chain
together (scenario -> tick -> anomaly -> risk alert -> incident -> approval -> action), and `causation_id` names the
event that directly caused this one.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.events import topics


class Severity(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


SEVERITY_RANK = {Severity.LOW: 1, Severity.MEDIUM: 2, Severity.HIGH: 3, Severity.CRITICAL: 4}


def max_severity(*values: str) -> Severity:
    present = [Severity(v) for v in values if v]
    return max(present, key=lambda s: SEVERITY_RANK[s]) if present else Severity.LOW


class ActionType(StrEnum):
    PAUSE_STRATEGY = "PAUSE_STRATEGY"
    CANCEL_ORDER = "CANCEL_ORDER"
    MODIFY_EXPOSURE_LIMIT = "MODIFY_EXPOSURE_LIMIT"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    ACTIVATE_STRATEGY = "ACTIVATE_STRATEGY"          # a person's request, executed only after compliance clears it
    REBALANCE_PORTFOLIO = "REBALANCE_PORTFOLIO"      # an approved rebalance plan, executed by the OMS in phases
    COMPLIANCE_RELEASE = "COMPLIANCE_RELEASE"        # a compliance officer releases a held intent


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- market-events ----------------------------------------------------------------------------------------------
class MarketTick(_Payload):
    symbol: str
    price: float = Field(gt=0)
    volume: int = Field(ge=0)
    bid: float = Field(gt=0)
    ask: float = Field(gt=0)
    prev_close: float = Field(gt=0)
    scenario: str = "normal"
    simulated: Literal[True] = True


# ---- market-anomalies -------------------------------------------------------------------------------------------
class MarketAnomalyDetected(_Payload):
    anomaly_id: str
    symbol: str
    anomaly_type: Literal["PRICE_MOVE", "VOLUME_SPIKE", "VOLATILITY"]
    severity: Severity
    price_change_percent: float | None = None
    window_seconds: int
    volume_ratio: float | None = None
    volatility_ratio: float | None = None
    description: str
    interpretation: str | None = None
    likely_drivers: list[str] = Field(default_factory=list)
    analysis_source: str = "deterministic"
    simulated: Literal[True] = True


# ---- risk-alerts ------------------------------------------------------------------------------------------------
class AffectedPosition(_Payload):
    symbol: str
    quantity: int
    market_value: float
    unrealized_pnl: float


class RiskAlertPayload(_Payload):
    alert_id: str
    strategy_id: str
    strategy_name: str
    alert_type: Literal["EXPOSURE_LIMIT_BREACH", "EXPOSURE_WARNING", "DRAWDOWN_BREACH", "CONCENTRATION_BREACH"]
    severity: Severity
    limit_value: float
    current_value: float
    excess_value: float
    excess_percent: float
    affected_positions: list[AffectedPosition]
    related_anomaly_ids: list[str] = Field(default_factory=list)
    symbols: list[str]
    description: str
    assessment: str | None = None
    recommended_mitigation: str | None = None
    analysis_source: str = "deterministic"


# ---- order-events -----------------------------------------------------------------------------------------------
class OrderEventPayload(_Payload):
    order_id: str
    strategy_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    quantity: int
    filled_quantity: int
    remaining_quantity: int
    limit_price: float
    status: str
    fill_quantity: int | None = None
    fill_price: float | None = None
    reject_reason: str | None = None
    simulated: Literal[True] = True


# ---- execution-alerts -------------------------------------------------------------------------------------------
class ExecutionAlertPayload(_Payload):
    alert_id: str
    alert_type: Literal["ORDER_EXECUTION_DELAYED", "ORDER_REJECTED", "PARTIAL_FILL_STALLED", "GATEWAY_DEGRADED",
                        "EXECUTION_DISCREPANCY"]
    severity: Severity
    order_id: str | None = None
    strategy_id: str | None = None
    symbol: str | None = None
    requested_quantity: int | None = None
    executed_quantity: int | None = None
    remaining_quantity: int | None = None
    delay_seconds: float | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    description: str
    assessment: str | None = None
    analysis_source: str = "deterministic"


# ---- incident-events --------------------------------------------------------------------------------------------
class IncidentPayload(_Payload):
    incident_id: str
    title: str
    severity: Severity
    status: str
    category: str
    affected_strategy_id: str | None = None
    affected_symbols: list[str] = Field(default_factory=list)
    alert_count: int = 0
    change: str = ""


# ---- approval-events --------------------------------------------------------------------------------------------
class ApprovalRequestedPayload(_Payload):
    approval_id: str
    kind: str = "INCIDENT_ACTION"
    incident_id: str | None = None
    subject_id: str | None = None
    required_role: str = "risk_manager"
    action_type: ActionType
    target_id: str
    requesting_agent: str
    reason: str


class ApprovalDecidedPayload(_Payload):
    approval_id: str
    kind: str = "INCIDENT_ACTION"
    incident_id: str | None = None
    decision: Literal["APPROVED", "REJECTED"]
    reviewer: str
    note: str | None = None


# ---- action-events ----------------------------------------------------------------------------------------------
class ActionPayload(_Payload):
    action_id: str
    approval_id: str
    incident_id: str | None = None
    action_type: ActionType
    params: dict[str, Any]
    status: str
    result: dict[str, Any] | None = None
    error: str | None = None


# ---- compliance-events ------------------------------------------------------------------------------------------
class StrategyActivationRequestedPayload(_Payload):
    strategy_id: str
    approval_id: str
    action_id: str
    requested_by: str
    mode: Literal["PAPER", "LIVE"] = "PAPER"
    params: dict[str, float] = Field(default_factory=dict)


class CompliancePayload(_Payload):
    review_id: str
    checkpoint: Literal["PRE_ACTIVATION", "PRE_RELEASE", "POST_EXECUTION"]
    subject_type: str
    subject_id: str
    strategy_id: str | None = None
    symbol: str | None = None
    status: str
    failed_rules: list[str] = Field(default_factory=list)
    summary: str
    approval_id: str | None = None
    action_id: str | None = None


# ---- portfolio-events -------------------------------------------------------------------------------------------
class PortfolioPayload(_Payload):
    strategy_id: str
    plan_id: str | None = None
    run_id: str | None = None
    status: str | None = None
    amount: float | None = None
    by: str | None = None
    summary: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


# ---- control ----------------------------------------------------------------------------------------------------
class ScenarioRequested(_Payload):
    scenario: Literal["start", "stop", "normal", "crash", "volume_spike", "high_volatility", "downtrend", "recovery",
                      "gateway_failure", "gateway_recovery", "poor_fills", "fills_normal"]
    symbol: str | None = None
    magnitude: float | None = None
    duration_ticks: int | None = None
    requested_by: str = "system"


class AgentCommand(_Payload):
    command: Literal["run", "governance_probe", "restart_consumer"]
    agent_id: str
    input: str | None = None
    requested_by: str = "system"


class DeadLetterPayload(_Payload):
    original_topic: str
    consumer: str
    error: str
    attempts: int
    original: dict[str, Any]


PAYLOADS: dict[str, tuple[str, type[BaseModel]]] = {
    "MarketTick": (topics.MARKET_EVENTS, MarketTick),
    "MarketAnomalyDetected": (topics.MARKET_ANOMALIES, MarketAnomalyDetected),
    "RiskAlert": (topics.RISK_ALERTS, RiskAlertPayload),
    "OrderSubmitted": (topics.ORDER_EVENTS, OrderEventPayload),
    "OrderAccepted": (topics.ORDER_EVENTS, OrderEventPayload),
    "OrderPartiallyFilled": (topics.ORDER_EVENTS, OrderEventPayload),
    "OrderFilled": (topics.ORDER_EVENTS, OrderEventPayload),
    "OrderRejected": (topics.ORDER_EVENTS, OrderEventPayload),
    "OrderCancelled": (topics.ORDER_EVENTS, OrderEventPayload),
    "OrderExecutionDelayed": (topics.EXECUTION_ALERTS, ExecutionAlertPayload),
    "ExecutionAlert": (topics.EXECUTION_ALERTS, ExecutionAlertPayload),
    "IncidentCreated": (topics.INCIDENT_EVENTS, IncidentPayload),
    "IncidentUpdated": (topics.INCIDENT_EVENTS, IncidentPayload),
    "IncidentReportGenerated": (topics.INCIDENT_EVENTS, IncidentPayload),
    "IncidentMitigated": (topics.INCIDENT_EVENTS, IncidentPayload),
    "IncidentResolved": (topics.INCIDENT_EVENTS, IncidentPayload),
    "ApprovalRequested": (topics.APPROVAL_EVENTS, ApprovalRequestedPayload),
    "ApprovalDecided": (topics.APPROVAL_EVENTS, ApprovalDecidedPayload),
    "ActionApproved": (topics.ACTION_EVENTS, ActionPayload),
    "ActionExecuted": (topics.ACTION_EVENTS, ActionPayload),
    "ActionFailed": (topics.ACTION_EVENTS, ActionPayload),
    "StrategyActivationRequested": (topics.COMPLIANCE_EVENTS, StrategyActivationRequestedPayload),
    "ComplianceHold": (topics.COMPLIANCE_EVENTS, CompliancePayload),
    "ComplianceCleared": (topics.COMPLIANCE_EVENTS, CompliancePayload),
    "ComplianceRejected": (topics.COMPLIANCE_EVENTS, CompliancePayload),
    "ComplianceAlert": (topics.COMPLIANCE_EVENTS, CompliancePayload),
    "RebalanceReviewRequested": (topics.PORTFOLIO_EVENTS, PortfolioPayload),
    "CashFlowRecorded": (topics.PORTFOLIO_EVENTS, PortfolioPayload),
    "HoldingsViabilityAssessed": (topics.PORTFOLIO_EVENTS, PortfolioPayload),
    "RebalancePlanProposed": (topics.PORTFOLIO_EVENTS, PortfolioPayload),
    "RebalanceRunUpdated": (topics.PORTFOLIO_EVENTS, PortfolioPayload),
    "ScenarioRequested": (topics.SIMULATION_CONTROL, ScenarioRequested),
    "AgentCommand": (topics.AGENT_COMMANDS, AgentCommand),
    "DeadLetter": (topics.DEAD_LETTER, DeadLetterPayload),
}


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=lambda: f"evt-{uuid.uuid4().hex}")
    event_type: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source: str
    correlation_id: str
    causation_id: str | None = None
    schema_version: int = 1
    payload: dict[str, Any]

    @field_validator("event_type")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in PAYLOADS:
            raise ValueError(f"unknown event_type {v!r}")
        return v

    @property
    def topic(self) -> str:
        return PAYLOADS[self.event_type][0]

    def typed(self) -> Any:
        """The payload as its Pydantic model (raises ValidationError for a malformed payload)."""
        return PAYLOADS[self.event_type][1].model_validate(self.payload)


def make_event(event_type: str, payload: BaseModel | dict[str, Any], *, source: str, correlation_id: str | None = None,
               causation: EventEnvelope | None = None, event_id: str | None = None) -> EventEnvelope:
    model = PAYLOADS[event_type][1]
    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
    model.model_validate(data)  # never publish an invalid payload
    corr = correlation_id or (causation.correlation_id if causation else f"corr-{uuid.uuid4().hex[:16]}")
    kwargs: dict[str, Any] = {"event_type": event_type, "source": source, "correlation_id": corr,
                              "causation_id": causation.event_id if causation else None, "payload": data}
    if event_id:
        kwargs["event_id"] = event_id
    return EventEnvelope(**kwargs)
