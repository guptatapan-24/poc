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

## Compliance Agent: `agents/compliance_agent`

Implements the Compliance Agent of the *Finflock Agentic Framework v1.1*, section 6.5 (figure 9: "three checkpoints,
one human sign-off"): it gathers the facts, applies the rule, drafts a decision note with a suggested outcome, and
leaves the decision to the compliance officer. Its only independent action is to hold an intent or block an activation.

| | |
|---|---|
| Consumes | `order-events` (OrderSubmitted, fills), `compliance-events` (StrategyActivationRequested), `approval-events` |
| Publishes | `compliance-events`: ComplianceHold, ComplianceCleared, ComplianceRejected, ComplianceAlert |
| Permissions | `compliance:read`, `compliance:write`, `orders:read`, `portfolio:read`, `approval:request`; deny `action:execute`, `orders:write` |
| Approvals | `approvals = ["request_compliance_signoff"]`: the officer's sign-off is a native ADK interrupt |
| Authority (framework §6.4) | L1 advise; hold is L3 protective |
| Model tier | `mid` |

Rules (`services/compliance_rules.py`, each with the basis the framework cites):

| Checkpoint | Rule | Severity | Basis |
|---|---|---|---|
| Before activation | SUITABILITY: strategy family suits the client's risk profile | soft | Risk Profile (Screen Plan §5.3) |
| Before activation | LIVE_GATE + ALGO_REGISTRATION: LIVE only with the live gate on and the algo registered | hard | Engine §8.6; SEBI retail algo framework |
| Before activation | PARAM_*_BAND: exposure, drawdown, concentration within the profile's preset bands | soft | Engine §19.2 |
| Before release | PRETRADE_RISK_ENABLED: refuse everything when off | hard | Engine §7.12.2 |
| Before release | KILL_SWITCH_CLEAR | hard | framework §6.4 |
| Before release | RESTRICTED_LIST, POSITION_LIMIT, ORDER_RATE, ORDER_TYPE (limit, not market) | soft | Engine §15.1 item 9 |
| After execution | LIMIT_RESPECTED, SLIPPAGE: surveillance findings (FLAGGED, no hold) | flag | Engine §8.8.3, §8.9 |

Outcome: PASSED is released at once; a **hard** failure is REJECTED with no sign-off possible; a **soft** failure is
HELD (orders keep `compliance_status = HELD`, so the OMS never sends them) and an ADK run drafts the decision note
(`draft_decision_note`), then asks for sign-off (`propose_signoff` validates, `request_compliance_signoff` interrupts).
Only a user with the `compliance_officer` role can decide; a risk manager gets 403 (separation of duties). Sign-off
releases the order or clears the activation; rejection or expiry rejects the order or blocks the activation.

**The gate is in the order path.** With `COMPLIANCE_GATE_ENABLED=true` (default), the simulated OMS only sends NEW
orders that compliance CLEARED, so a stopped Compliance Agent stops trading (fail closed, as the framework's engine).

**Activation.** A PM requests activation or a limit change (`POST /api/strategies/{id}/activate`); that request is
recorded as the person's approved decision, and the Action Service executes `ACTIVATE_STRATEGY` only after the
pre-activation review is PASSED or OVERRIDDEN.

**Record pack.** `GET /api/compliance/record-pack/{incident|order|strategy|review|plan}/{id}` exports the subject,
its compliance reviews, approvals, actions, the audit trail and the AI-use log (each ADK run: agent, model, tokens,
tool calls, refusals, output), for the framework's "record pack: evidence, approvals and the AI-use log".

## Portfolio Rebalancer: `agents/rebalancer_agent`

Implements the framework's Rebalancing Agent (section 6.5, figure 10: preview, explain, review, approve, run and
monitor), extended with holdings viability scoring and suggested picks. It never invents trades: the deterministic
preview is the "engine"; the agent explains it.

| | |
|---|---|
| Consumes | `portfolio-events` (RebalanceReviewRequested, CashFlowRecorded, RebalanceRunUpdated), `market-anomalies` (on a holding), `approval-events`; plus a scheduled review |
| Publishes | `portfolio-events`: HoldingsViabilityAssessed, RebalancePlanProposed; `action-events`: ActionApproved |
| Permissions | `portfolio:read`, `market:read`, `rebalance:preview`, `rebalance:write`, `approval:request`; deny `action:execute`, `orders:write` |
| Approvals | `approvals = ["request_rebalance_approval"]` (the PM, role `risk_manager`) |
| Authority | L2 prepare. L3 "in-policy PAPER rebalances on its own" is the framework's phase 3, not enabled |
| Model tier | `mid` |

**The portfolio.** `STRAT-CORE-04`, "Core Equity Model Portfolio" (₹30 L capital, ₹27 L exposure limit), over a
17-name simulated NSE universe with SIMULATED fundamentals (P/E, ROE, debt/equity, EPS growth, dividend yield).
It trades only through approved rebalance runs.

**Viability** (`services/viability.py`), 0-100 per name: quality 25% (ROE, debt/equity), valuation 20% (P/E against
the universe median), growth 20% (EPS growth), momentum 20% (simulated price change over 30 minutes), risk 15%
(volatility against the median, distance below the day's high). Bands are neutral by design (framework §8, research
labels): STRONG ≥ 65, NEUTRAL 50-65, WEAK < 50. Notes explain each score ("earnings shrinking", "rich valuation").

**Suggested picks**: the best STRONG names not held and not restricted, at most two names per sector.

**Preview** (`services/rebalance.py`): WEAK or restricted holdings are exited; kept holdings plus picks fill up to
8 names, weighted by score with a 20% cap, invested up to the exposure limit less a 2% cash buffer. The engine rules
from the framework then apply, each suppressed trade with its reason: drift below the 1% band, notional below ₹10,
cost above benefit, the 25% one-sided turnover cap, the 2% cash buffer, and buys of restricted names.

**Run.** Approved: the Action Service creates a run; the OMS submits the sells, releases the buys only when the sells
reach a 0.95 fill ratio, and ends COMPLETE or BLOCKED (with the stage that failed: e.g. a sell held by compliance).
Every order passes the Compliance Agent's pre-release checkpoint. An ADK run explains the outcome and proposes the
next step when blocked.
