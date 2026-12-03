"""Kafka-compatible topics. Every topic is created at start-up (idempotently) by `ensure_topics`."""

MARKET_EVENTS = "market-events"
MARKET_ANOMALIES = "market-anomalies"
RISK_ALERTS = "risk-alerts"
ORDER_EVENTS = "order-events"
EXECUTION_ALERTS = "execution-alerts"
INCIDENT_EVENTS = "incident-events"
APPROVAL_EVENTS = "approval-events"
ACTION_EVENTS = "action-events"
COMPLIANCE_EVENTS = "compliance-events"     # activation requests, holds, clearances, rejections, surveillance
PORTFOLIO_EVENTS = "portfolio-events"       # reviews, cash flows, viability, rebalance plans and runs
# supporting topics
SIMULATION_CONTROL = "simulation-control"   # dashboard -> simulator (scenarios)
AGENT_COMMANDS = "agent-commands"           # dashboard -> agent workers (manual run, probe, consumer restart)
DEAD_LETTER = "dead-letter"                 # events that failed repeatedly

ALL_TOPICS = [MARKET_EVENTS, MARKET_ANOMALIES, RISK_ALERTS, ORDER_EVENTS, EXECUTION_ALERTS, INCIDENT_EVENTS,
              APPROVAL_EVENTS, ACTION_EVENTS, COMPLIANCE_EVENTS, PORTFOLIO_EVENTS, SIMULATION_CONTROL, AGENT_COMMANDS, DEAD_LETTER]
