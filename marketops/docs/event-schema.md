# Event schema

Source of truth: `backend/app/events/schemas.py` (Pydantic models) and `backend/app/events/topics.py`.

## Envelope

Every message on every topic is a JSON `EventEnvelope`:

| Field | Type | Meaning |
|---|---|---|
| `event_id` | string | Unique id, `evt-<uuid>`. **The idempotency key**: a consumer processes an event id once |
| `event_type` | string | One of the types below; unknown types are rejected |
| `timestamp` | ISO-8601 UTC | When the event was created |
| `source` | string | The producing service (`market-simulator`, `market_agent`, `incident_coordinator`, ...) |
| `correlation_id` | string | Ties a causal chain together: scenario → ticks → anomaly → risk alert → incident → approval → action |
| `causation_id` | string or null | The event that directly caused this one, when known |
| `schema_version` | int | 1 |
| `payload` | object | Validated against the event type's model; extra fields are forbidden |

`make_event()` validates the payload before anything is published, so an invalid event cannot leave a producer.
Consumers validate again (`EventEnvelope` then `typed()`); a message that fails either check is dead-lettered.

Kafka record key: the aggregate the event belongs to (symbol, strategy, order or incident id), so the events of one
aggregate stay in order within a partition. Headers carry `event_type` and `correlation_id`.

## Topics

| Topic | Purpose | Event types | Producers | Consumers |
|---|---|---|---|---|
| `market-events` | Simulated price/volume updates | MarketTick | simulator | market agent |
| `market-anomalies` | Detected market anomalies | MarketAnomalyDetected | market agent | risk agent, coordinator |
| `risk-alerts` | Portfolio and strategy risk alerts | RiskAlert | risk agent | coordinator |
| `order-events` | Order lifecycle | OrderSubmitted, OrderAccepted, OrderPartiallyFilled, OrderFilled, OrderRejected, OrderCancelled | simulator | execution agent |
| `execution-alerts` | Execution problems | OrderExecutionDelayed, ExecutionAlert | execution agent | coordinator |
| `incident-events` | Incident lifecycle | IncidentCreated, IncidentUpdated, IncidentReportGenerated, IncidentMitigated, IncidentResolved | coordinator, API | (dashboard via recorder) |
| `approval-events` | Approval requests and human decisions | ApprovalRequested, ApprovalDecided | coordinator, API | coordinator |
| `action-events` | Approved and executed actions | ActionApproved, ActionExecuted, ActionFailed | coordinator, Action Service | Action Service, coordinator |
| `compliance-events` | Activation requests and compliance outcomes | StrategyActivationRequested, ComplianceHold, ComplianceCleared, ComplianceRejected, ComplianceAlert | API, compliance agent | compliance agent, Action Service |
| `portfolio-events` | Reviews, cash flows, viability, plans, runs | RebalanceReviewRequested, CashFlowRecorded, HoldingsViabilityAssessed, RebalancePlanProposed, RebalanceRunUpdated | API, rebalancer, simulator | rebalancer |
| `simulation-control` | Scenario requests | ScenarioRequested | API | simulator |
| `agent-commands` | Manual run, governance probe, consumer restart | AgentCommand | API | every agent worker |
| `dead-letter` | Events a consumer gave up on | DeadLetter | every consumer | (recorder; durable copy in `dead_letters`) |

Every topic is also read by the API's event recorder (its own group), which stores events for the Event Explorer and
pushes them over the WebSocket. Topics are created at start-up by every service (`ensure_topics`, idempotent),
3 partitions each by default (`KAFKA_TOPIC_PARTITIONS`).

## Payloads

**MarketTick**: `symbol, price, volume, bid, ask, prev_close, scenario, simulated=true`

**MarketAnomalyDetected**: `anomaly_id, symbol, anomaly_type (PRICE_MOVE | VOLUME_SPIKE | VOLATILITY), severity,
price_change_percent, window_seconds, volume_ratio, volatility_ratio, description, interpretation, likely_drivers[],
analysis_source, simulated=true`

```json
{
  "event_type": "MarketAnomalyDetected",
  "source": "market_agent",
  "correlation_id": "scn-crash-105353-reliance",
  "payload": {
    "anomaly_id": "ANM-6A3173DEF302", "symbol": "RELIANCE", "anomaly_type": "PRICE_MOVE", "severity": "HIGH",
    "price_change_percent": -4.27, "window_seconds": 600, "volume_ratio": 5.0, "volatility_ratio": null,
    "description": "Unusual downward price movement of -4.27% within 10 minutes (from 1285.56 to 1230.66); trading volume 5.0x the recent median",
    "interpretation": "RELIANCE fell 4.27% ... Watch for strategies holding RELIANCE adding exposure into the move.",
    "likely_drivers": ["Aggressive selling / liquidation pressure on heavy volume"],
    "analysis_source": "offline-policy", "simulated": true
  }
}
```

**RiskAlert**: `alert_id, strategy_id, strategy_name, alert_type (EXPOSURE_LIMIT_BREACH | EXPOSURE_WARNING |
DRAWDOWN_BREACH | CONCENTRATION_BREACH), severity, limit_value, current_value, excess_value, excess_percent,
affected_positions[{symbol, quantity, market_value, unrealized_pnl}], related_anomaly_ids[], symbols[], description,
assessment, recommended_mitigation, analysis_source`

**Order events**: `order_id, strategy_id, symbol, side, quantity, filled_quantity, remaining_quantity, limit_price,
status, fill_quantity, fill_price, reject_reason, simulated=true`

**OrderExecutionDelayed / ExecutionAlert**: `alert_id, alert_type (ORDER_EXECUTION_DELAYED | PARTIAL_FILL_STALLED |
GATEWAY_DEGRADED | EXECUTION_DISCREPANCY | ORDER_REJECTED), severity, order_id, strategy_id, symbol,
requested_quantity, executed_quantity, remaining_quantity, delay_seconds, metrics, description, assessment,
analysis_source`

**Incident events**: `incident_id, title, severity, status, category, affected_strategy_id, affected_symbols[],
alert_count, change`

**ApprovalRequested**: `approval_id, incident_id, action_type, target_id, requesting_agent, reason`

**ApprovalDecided**: `approval_id, incident_id, decision (APPROVED | REJECTED), reviewer, note`

**ActionApproved / ActionExecuted / ActionFailed**: `action_id, approval_id, incident_id, action_type
(PAUSE_STRATEGY | CANCEL_ORDER | MODIFY_EXPOSURE_LIMIT | EMERGENCY_STOP), params, status, result, error`

**ScenarioRequested**: `scenario (start | stop | normal | crash | volume_spike | high_volatility | downtrend |
recovery | gateway_failure | gateway_recovery | poor_fills | fills_normal), symbol, magnitude, duration_ticks, requested_by`

**StrategyActivationRequested**: `strategy_id, approval_id, action_id, requested_by, mode (PAPER | LIVE), params`

**ComplianceHold / Cleared / Rejected / Alert**: `review_id, checkpoint (PRE_ACTIVATION | PRE_RELEASE |
POST_EXECUTION), subject_type, subject_id, strategy_id, symbol, status, failed_rules[], summary, approval_id,
action_id` (Cleared with an `action_id` tells the Action Service to execute a cleared activation)

**Portfolio events**: `strategy_id, plan_id, run_id, status, amount, by, summary, data`

**ApprovalRequested / ApprovalDecided** also carry `kind` (INCIDENT_ACTION | REBALANCE | COMPLIANCE_SIGNOFF) and,
for requests, `required_role`; `incident_id` is null for non-incident approvals.

**AgentCommand**: `command (run | governance_probe | restart_consumer), agent_id, input, requested_by`

**DeadLetter**: `original_topic, consumer, error, attempts, original` (the original envelope, or the raw bytes)

## Delivery semantics

At-least-once. Producers use `acks=all` with the idempotent producer and retry transient errors. Consumers disable
auto-commit and commit an offset only after the event is processed or dead-lettered. Exactly-once is not assumed for
the application as a whole; instead every consumer is idempotent (see
[architecture.md](architecture.md#reliability)).
