# Agent design

Every agent follows the same pattern:

1. **Deterministic detection** in Python decides *whether* something is wrong and computes every figure.
2. An **ADK run** (`Agent.from_file(agent.toml)`) gets those figures as a `<facts>` block, investigates with read
   tools, and publishes through a write tool whose arguments are validated with Pydantic. The model contributes
   interpretation, never numbers.
3. If the run fails or never publishes, the worker publishes the deterministic finding
   (`analysis_source = "deterministic_fallback"`).

Each worker also answers `agent-commands` (manual run, governance probe, consumer restart) and heartbeats every 10 s.

## Market Intelligence Agent: `agents/market_agent`

| | |
|---|---|
| Consumes | `market-events` (MarketTick) |
| Publishes | `market-anomalies` (MarketAnomalyDetected) |
| Permissions | `market:read`, `market:write`; deny `action:execute`, `orders:write` |
| Tools | `get_market_snapshot`, `get_price_history` (market:read); `publish_market_anomaly` (market:write) |
| Model tier | `mid` |

Detection (`services/market_analytics.py`), per symbol over a rolling 10-minute window, at least 30 samples:

- **PRICE_MOVE**: largest move of the current price from the window's high (drop) or low (rise).
  2.5% MEDIUM, 4% HIGH, 7% CRITICAL.
- **VOLUME_SPIKE**: mean of the last 3 tick volumes over the median of the rest. 4x MEDIUM, 7x HIGH.
- **VOLATILITY**: standard deviation of the last 20 log returns over the baseline of the rest. 3x MEDIUM, 5x HIGH.

Signals firing on the same tick merge into one finding (primary type: price > volatility > volume). An ongoing
condition is reported once; again only if it escalates in severity, becomes a price move, or worsens by 1.5 points.
On restart, the window and the last reports are rebuilt from PostgreSQL.

## Risk Analysis Agent: `agents/risk_agent`

| | |
|---|---|
| Consumes | `market-anomalies`; plus a timer every `RISK_EVAL_SECONDS` (3 s) |
| Publishes | `risk-alerts` (RiskAlert) |
| Permissions | `portfolio:read`, `market:read`, `risk:read`, `risk:write`; deny `action:execute`, `orders:write` |
| Tools | `get_strategy_exposure` (portfolio:read), `get_recent_anomalies` (market:read), `publish_risk_alert` (risk:write) |
| Model tier | `mid` |

Calculations (`services/risk_calc.py`): market value, gross and net exposure, unrealised and realised P&L, equity,
drawdown from the session's peak equity (snapshots in `risk_snapshots`), concentration, utilisation. Limit checks:

| Alert | Condition | Severity |
|---|---|---|
| EXPOSURE_LIMIT_BREACH | gross exposure > limit | excess ≤5% MEDIUM, ≤15% HIGH, >15% CRITICAL |
| EXPOSURE_WARNING | utilisation ≥95% | LOW |
| DRAWDOWN_BREACH | drawdown > limit | ≤1.2x MEDIUM, ≤1.6x HIGH, more CRITICAL |
| CONCENTRATION_BREACH | top position share > limit | MEDIUM, HIGH if >10 points over |

One ACTIVE alert per (strategy, type): re-alerted only on escalation (the old one becomes SUPERSEDED), CLEARED when
the breach ends. A new alert links anomalies on the strategy's symbols from the last 10 minutes and inherits the
triggering anomaly's correlation id. The agent never trades.

## Execution Monitoring Agent: `agents/execution_agent`

| | |
|---|---|
| Consumes | `order-events`; plus a scan every 5 s |
| Publishes | `execution-alerts` (OrderExecutionDelayed, ExecutionAlert) |
| Permissions | `orders:read`, `execution:read`, `execution:write`; deny `action:execute`, `orders:write` |
| Tools | `get_order_details` (orders:read), `get_execution_stats` (execution:read), `publish_execution_alert` (execution:write) |
| Model tier | `low` |

- **ORDER_EXECUTION_DELAYED / PARTIAL_FILL_STALLED**: a working order older than `EXECUTION_DELAY_SECONDS`
  (default 45 s for the demo; 15 minutes in production), measured from the last fill if partly filled. Severity by
  multiple of the threshold: 1x MEDIUM, 2x HIGH, 4x CRITICAL. Includes requested, executed and remaining quantity
  and the delay.
- **GATEWAY_DEGRADED**: ≥5 rejections in a minute, or ≥5 orders delayed at once (≥10: CRITICAL).
- **EXECUTION_DISCREPANCY**: an order reports more filled quantity than its recorded executions.

## Incident Coordinator: `agents/incident_agent`

| | |
|---|---|
| Consumes | `market-anomalies`, `risk-alerts`, `execution-alerts`, `approval-events`, `action-events` |
| Publishes | `incident-events`, `approval-events` (ApprovalRequested), `action-events` (ActionApproved) |
| Permissions | `incident:read/write`, `portfolio:read`, `market:read`, `risk:read`, `orders:read`, `execution:read`, `approval:request`; deny `action:execute`, `orders:write` |
| Approvals | `approvals = ["request_action_approval"]` (native ADK interrupt) |
| Tools | `get_incident_details`, `get_strategy_state`, `submit_incident_report`, `propose_action`, `request_action_approval` |
| Model tier | `high` |

**Correlation** (`services/correlation.py`, deterministic): an alert joins an open or recently mitigated incident
with the same correlation id, the same strategy, or an overlapping symbol, within 10 minutes. Execution alerts only
join execution incidents, and an open gateway incident absorbs them. Each alert event links to exactly one incident
(unique `alert_event_id`).

**Assessment** from all of an incident's alerts:

| Alerts | Title | Severity | Policy action |
|---|---|---|---|
| market anomaly + exposure/drawdown breach | Critical Market Risk Exposure | CRITICAL if either is ≥HIGH | PAUSE_STRATEGY |
| risk breach only | Strategy Risk Limit Breach | max of alerts | PAUSE_STRATEGY if ≥HIGH |
| market anomaly only | Abnormal Market Movement | max | none (monitor) |
| delayed order | Delayed Order Execution | max | CANCEL_ORDER (most delayed working order) |
| gateway degraded | Trading Gateway Degradation | max | EMERGENCY_STOP if CRITICAL |

**Investigation** starts when the incident needs one (HIGH or above, or a policy action) and no alert has arrived for
`INVESTIGATION_SETTLE_SECONDS`; again only if the severity escalates. The run writes the report, then
`propose_action` validates the action (known target, belongs to the incident, strategy still ACTIVE, emergency stop
only for CRITICAL, one request per incident, action and target), and `request_action_approval` pauses the run for a
person. If an LLM skips the request, the worker asks once more with an explicit follow-up run.

**After the decision**: approve → the ADK run resumes, the tool queues the action (`ActionApproved`). Reject or
expiry → the run is answered with reject, nothing executes, the incident reopens. `ActionExecuted` → MITIGATED.

## Action Service: `services/action_worker.py` (not an LLM agent)

Consumes `ActionApproved`; publishes `ActionExecuted` / `ActionFailed`. Before executing it checks that the approval
exists, belongs to this action, is APPROVED by a recorded human reviewer, was decided before it expired, and that the
action type and parameters equal what was approved. Then it performs one of:

| Action | Effect (simulated) |
|---|---|
| PAUSE_STRATEGY | strategy ACTIVE → PAUSED (submits no new orders) |
| CANCEL_ORDER | working order → CANCELLED |
| MODIFY_EXPOSURE_LIMIT | new limit, positive and at most 2x capital |
| EMERGENCY_STOP | every strategy HALTED, every working order CANCELLED |

An EXECUTED action is never executed again; a failed validation leaves the action BLOCKED and audited.
