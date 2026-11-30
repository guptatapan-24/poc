"""Relational model. Business state lives here; event payloads are kept as JSONB only where they are the record itself.

All market and trading data is SIMULATED (paper trading); nothing here represents a real account.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.session import Base

__all__ = ["Base", "User", "AgentRecord", "Instrument", "MarketData", "Portfolio", "Strategy", "Position", "Order",
           "Execution", "EventRecord", "EventProcessing", "DeadLetter", "FaultInjection", "MarketAnomaly", "RiskAlert",
           "ExecutionAlert", "RiskSnapshot", "Incident", "IncidentAlert", "Approval", "Action", "AgentExecution", "AuditLog"]

Money = Numeric(18, 2)
Price = Numeric(14, 4)


def ts_now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)  # risk_manager (may approve), analyst (read only)
    created_at: Mapped[datetime] = ts_now()


class AgentRecord(Base):
    __tablename__ = "agents"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    config_path: Mapped[str] = mapped_column(String(256), default="")
    permissions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    denied: Mapped[list[str]] = mapped_column(JSONB, default=list)
    approvals: Mapped[list[str]] = mapped_column(JSONB, default=list)
    limits: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    tools: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    model: Mapped[str] = mapped_column(String(128), default="")
    llm_mode: Mapped[str] = mapped_column(String(16), default="offline")
    status: Mapped[str] = mapped_column(String(32), default="STOPPED")  # RUNNING, IDLE, PROCESSING, STOPPED, DEGRADED
    last_heartbeat: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_execution_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = ts_now()


class Instrument(Base):
    """Latest simulated quote per symbol (the simulator owns this)."""
    __tablename__ = "instruments"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sector: Mapped[str] = mapped_column(String(64), default="")
    last_price: Mapped[Decimal] = mapped_column(Price, nullable=False)
    prev_close: Mapped[Decimal] = mapped_column(Price, nullable=False)
    day_high: Mapped[Decimal] = mapped_column(Price, nullable=False)
    day_low: Mapped[Decimal] = mapped_column(Price, nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, default=0)
    scenario: Mapped[str] = mapped_column(String(32), default="normal")
    updated_at: Mapped[datetime] = ts_now()


class MarketData(Base):
    __tablename__ = "market_data"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), ForeignKey("instruments.symbol"), nullable=False)
    price: Mapped[Decimal] = mapped_column(Price, nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    scenario: Mapped[str] = mapped_column(String(32), default="normal")
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (Index("ix_market_data_symbol_ts", "symbol", "ts"),)


class Portfolio(Base):
    __tablename__ = "portfolios"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    base_currency: Mapped[str] = mapped_column(String(8), default="INR")
    created_at: Mapped[datetime] = ts_now()
    strategies: Mapped[list[Strategy]] = relationship(back_populates="portfolio")


class Strategy(Base):
    __tablename__ = "strategies"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    portfolio_id: Mapped[str] = mapped_column(String(32), ForeignKey("portfolios.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(32), default="rebalance")  # mean_reversion, momentum, rebalance
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")  # ACTIVE, PAUSED, HALTED
    capital: Mapped[Decimal] = mapped_column(Money, nullable=False)
    max_exposure: Mapped[Decimal] = mapped_column(Money, nullable=False)
    max_drawdown_pct: Mapped[float] = mapped_column(Float, nullable=False)
    max_concentration_pct: Mapped[float] = mapped_column(Float, default=100.0)
    symbols: Mapped[list[str]] = mapped_column(JSONB, default=list)
    updated_at: Mapped[datetime] = ts_now()
    portfolio: Mapped[Portfolio] = relationship(back_populates="strategies")


class Position(Base):
    __tablename__ = "positions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(32), ForeignKey("strategies.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), ForeignKey("instruments.symbol"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    avg_price: Mapped[Decimal] = mapped_column(Price, default=0)
    realized_pnl: Mapped[Decimal] = mapped_column(Money, default=0)
    updated_at: Mapped[datetime] = ts_now()
    __table_args__ = (UniqueConstraint("strategy_id", "symbol", name="uq_position_strategy_symbol"),)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(32), ForeignKey("strategies.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), ForeignKey("instruments.symbol"), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY, SELL
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    filled_quantity: Mapped[int] = mapped_column(Integer, default=0)
    limit_price: Mapped[Decimal] = mapped_column(Price, nullable=False)
    avg_fill_price: Mapped[Decimal | None] = mapped_column(Price)
    status: Mapped[str] = mapped_column(String(20), default="NEW")  # NEW, PENDING, PARTIALLY_FILLED, FILLED, REJECTED, CANCELLED
    reject_reason: Mapped[str | None] = mapped_column(String(128))
    submitted_at: Mapped[datetime] = ts_now()
    updated_at: Mapped[datetime] = ts_now()
    last_fill_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_orders_status", "status"), Index("ix_orders_strategy", "strategy_id"))


class Execution(Base):
    __tablename__ = "executions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(32), ForeignKey("orders.id"), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Price, nullable=False)
    executed_at: Mapped[datetime] = ts_now()


class EventRecord(Base):
    """Every event seen on the broker (written by the event recorder). The payload is the event, so JSONB."""
    __tablename__ = "events"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    topic: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    causation_id: Mapped[str | None] = mapped_column(String(64))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    partition: Mapped[int | None] = mapped_column(Integer)
    offset: Mapped[int | None] = mapped_column(BigInteger)
    recorded_at: Mapped[datetime] = ts_now()
    __table_args__ = (Index("ix_events_type_ts", "event_type", "ts"), Index("ix_events_correlation", "correlation_id"),
                      Index("ix_events_ts", "ts"))


class EventProcessing(Base):
    """Idempotency and processing state: one row per (consumer, event)."""
    __tablename__ = "event_processing"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    consumer: Mapped[str] = mapped_column(String(64), nullable=False)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    topic: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # PROCESSING, PROCESSED, FAILED, DEAD_LETTERED
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    first_seen_at: Mapped[datetime] = ts_now()
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("consumer", "event_id", name="uq_processing_consumer_event"),
                      Index("ix_processing_event", "event_id"), Index("ix_processing_status", "status"))


class DeadLetter(Base):
    __tablename__ = "dead_letters"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    consumer: Mapped[str] = mapped_column(String(64), nullable=False)
    topic: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), default="unknown")
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    error: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    replayed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = ts_now()
    __table_args__ = (UniqueConstraint("consumer", "event_id", name="uq_dead_letter_consumer_event"),)


class FaultInjection(Base):
    """Failure-scenario switches for the reliability demo. Read by consumers before handling an event."""
    __tablename__ = "fault_injections"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    consumer: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str | None] = mapped_column(String(64))
    remaining: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = ts_now()


class MarketAnomaly(Base):
    __tablename__ = "market_anomalies"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    anomaly_type: Mapped[str] = mapped_column(String(32), nullable=False)  # PRICE_MOVE, VOLUME_SPIKE, VOLATILITY
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    interpretation: Mapped[str | None] = mapped_column(Text)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    analysis_source: Mapped[str] = mapped_column(String(32), default="deterministic")
    status: Mapped[str] = mapped_column(String(16), default="DETECTED")  # DETECTED, PUBLISHED
    trigger_event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    adk_run_id: Mapped[str | None] = mapped_column(String(64))
    detected_at: Mapped[datetime] = ts_now()


class RiskAlert(Base):
    __tablename__ = "risk_alerts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(32), ForeignKey("strategies.id"), nullable=False, index=True)
    alert_type: Mapped[str] = mapped_column(String(32), nullable=False)  # EXPOSURE_LIMIT_BREACH, DRAWDOWN_BREACH, ...
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    affected_positions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    related_anomaly_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    description: Mapped[str] = mapped_column(Text, default="")
    assessment: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    analysis_source: Mapped[str] = mapped_column(String(32), default="deterministic")
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")  # ACTIVE, SUPERSEDED, CLEARED
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    adk_run_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = ts_now()
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionAlert(Base):
    __tablename__ = "execution_alerts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    alert_type: Mapped[str] = mapped_column(String(40), nullable=False)  # ORDER_EXECUTION_DELAYED, ...
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("orders.id"))
    strategy_id: Mapped[str | None] = mapped_column(String(32))
    symbol: Mapped[str | None] = mapped_column(String(32))
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    assessment: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    analysis_source: Mapped[str] = mapped_column(String(32), default="deterministic")
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")  # ACTIVE, SUPERSEDED, CLEARED
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    adk_run_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = ts_now()


class RiskSnapshot(Base):
    """Strategy-level risk metrics computed by the Risk Agent's deterministic engine (for drawdown and charts)."""
    __tablename__ = "risk_snapshots"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(32), ForeignKey("strategies.id"), nullable=False)
    equity: Mapped[Decimal] = mapped_column(Money, nullable=False)
    gross_exposure: Mapped[Decimal] = mapped_column(Money, nullable=False)
    unrealized_pnl: Mapped[Decimal] = mapped_column(Money, nullable=False)
    drawdown_pct: Mapped[float] = mapped_column(Float, nullable=False)
    concentration_pct: Mapped[float] = mapped_column(Float, nullable=False)
    ts: Mapped[datetime] = ts_now()
    __table_args__ = (Index("ix_risk_snapshots_strategy_ts", "strategy_id", "ts"),)


class Incident(Base):
    __tablename__ = "incidents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="OPEN")  # OPEN, INVESTIGATING, AWAITING_APPROVAL, MITIGATED, RESOLVED
    category: Mapped[str] = mapped_column(String(32), default="MARKET")  # MARKET, RISK, MARKET_RISK, EXECUTION
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    affected_strategy_id: Mapped[str | None] = mapped_column(String(32))
    affected_symbols: Mapped[list[str]] = mapped_column(JSONB, default=list)
    findings: Mapped[list[str]] = mapped_column(JSONB, default=list)
    recommendation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    investigation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    analysis_source: Mapped[str | None] = mapped_column(String(32))
    needs_investigation: Mapped[bool] = mapped_column(Boolean, default=False)
    investigated_severity: Mapped[str | None] = mapped_column(String(16))
    last_alert_at: Mapped[datetime] = ts_now()
    created_at: Mapped[datetime] = ts_now()
    updated_at: Mapped[datetime] = ts_now()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_incidents_status", "status"),)


class IncidentAlert(Base):
    __tablename__ = "incident_alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(32), ForeignKey("incidents.id"), nullable=False, index=True)
    alert_event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)  # one incident per alert event
    alert_id: Mapped[str] = mapped_column(String(32), nullable=False)
    alert_kind: Mapped[str] = mapped_column(String(24), nullable=False)  # MARKET_ANOMALY, RISK, EXECUTION
    alert_type: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    linked_at: Mapped[datetime] = ts_now()


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(32), ForeignKey("incidents.id"), nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    action_params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    target_id: Mapped[str] = mapped_column(String(64), default="")
    requesting_agent: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    risk_assessment: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")  # DRAFT, PENDING, APPROVED, REJECTED, EXPIRED
    reviewer: Mapped[str | None] = mapped_column(String(64))
    decision_note: Mapped[str | None] = mapped_column(Text)
    adk_run_id: Mapped[str | None] = mapped_column(String(64))
    adk_approval_id: Mapped[str | None] = mapped_column(String(128))
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    created_at: Mapped[datetime] = ts_now()
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("adk_run_id", "adk_approval_id", name="uq_approval_adk"),
                      Index("ix_approvals_status", "status"))


class Action(Base):
    __tablename__ = "actions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    approval_id: Mapped[str] = mapped_column(String(32), ForeignKey("approvals.id"), unique=True, nullable=False)
    incident_id: Mapped[str] = mapped_column(String(32), ForeignKey("incidents.id"), nullable=False)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="APPROVED")  # APPROVED, EXECUTED, FAILED, BLOCKED
    executed_by: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = ts_now()
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentExecution(Base):
    __tablename__ = "agent_executions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(64), ForeignKey("agents.id"), nullable=False)
    adk_run_id: Mapped[str | None] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(String(64), default="")
    trigger_event_id: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="RUNNING")  # RUNNING, SUCCEEDED, FAILED, WAITING_APPROVAL
    adk_status: Mapped[str | None] = mapped_column(String(32))
    stop_reason: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(128), default="")
    steps: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    denied_calls: Mapped[int] = mapped_column(Integer, default=0)
    output: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    telemetry: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    started_at: Mapped[datetime] = ts_now()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (Index("ix_agent_exec_agent_started", "agent_id", "started_at"),
                      Index("ix_agent_exec_run", "adk_run_id"))


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = ts_now()
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)  # human, agent, service, system
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    __table_args__ = (Index("ix_audit_entity", "entity_type", "entity_id"), Index("ix_audit_correlation", "correlation_id"),
                      Index("ix_audit_ts", "ts"))
