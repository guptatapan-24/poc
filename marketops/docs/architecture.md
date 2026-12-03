# Architecture

MarketOps is a set of independent processes that only talk through Kafka-compatible topics (Redpanda) and share
business state in PostgreSQL. Four of them are ADK agents; none of them calls another directly.

All market data, orders and positions are SIMULATED. There is no broker connection anywhere in the code.

## Components

```mermaid
flowchart TB
    subgraph sim["Simulation engine (simulator)"]
        MD["Market data model<br/>seeded GBM + scenarios"]
        OMS["Paper OMS + venue<br/>acks, partial fills, rejections, stuck orders"]
    end
    subgraph broker["Redpanda"]
        T1[(market-events)]
        T2[(order-events)]
        T3[(market-anomalies)]
        T4[(risk-alerts)]
        T5[(execution-alerts)]
        T6[(incident-events)]
        T7[(approval-events)]
        T8[(action-events)]
        T9[(simulation-control / agent-commands / dead-letter)]
    end
    MA["Market Intelligence Agent<br/>(ADK)"]
    RA["Risk Analysis Agent<br/>(ADK)"]
    EA["Execution Monitoring Agent<br/>(ADK)"]
    IC["Incident Coordinator<br/>(ADK, native approval gate)"]
    AS["Action Service<br/>(deterministic, sole action:execute)"]
    API["FastAPI + event recorder + WebSocket"]
    UI["React dashboard"]
    PG[("PostgreSQL")]

    MD --> T1
    OMS --> T2
    T1 --> MA --> T3
    T3 --> RA --> T4
    T2 --> EA --> T5
    T3 & T4 & T5 --> IC --> T6
    IC --> T7
    T7 --> IC
    IC -- ActionApproved --> T8 --> AS
    AS -- ActionExecuted --> T8 --> IC
    UI <--> API
    API -- ScenarioRequested --> T9 --> sim
    API -- ApprovalDecided --> T7
    broker -. every event .-> API
    sim & MA & RA & EA & IC & AS & API --- PG
```

| Process | Consumes | Produces | Consumer group |
|---|---|---|---|
| simulator | simulation-control | market-events, order-events | marketops-simulator |
| market-agent | market-events | market-anomalies | marketops-market_agent |
| risk-agent | market-anomalies (+ a 3 s timer) | risk-alerts | marketops-risk_agent |
| execution-agent | order-events (+ a 5 s scan) | execution-alerts | marketops-execution_agent |
| incident-coordinator | market-anomalies, risk-alerts, execution-alerts, approval-events, action-events | incident-events, approval-events, action-events | marketops-incident_coordinator |
| compliance-agent | order-events, compliance-events, approval-events | compliance-events | marketops-compliance_agent |
| rebalancer-agent | portfolio-events, market-anomalies, approval-events (+ scheduled review) | portfolio-events, approval-events, action-events | marketops-rebalancer_agent |
| action-service | action-events, compliance-events | action-events | marketops-action-service |
| api | every topic (recorder, observer only) | simulation-control, agent-commands, approval-events | marketops-event-recorder |

Each agent worker also has a second group on `agent-commands` (manual run, governance probe, consumer restart).

**Responsibilities.** ADK: what an agent may do inside a run, the human-approval interrupt and its checkpointed
resume, limits, telemetry. Redpanda: persistence and at-least-once delivery. Application: idempotency, retries,
dead letters, correlation, approval rules, re-validation before execution. PostgreSQL: business state and the audit
trail. See [adk-integration.md](adk-integration.md).

## How a market event travels through the system

The crash scenario, as it actually runs (`tests/test_pipeline.py` asserts each step):

1. **Dashboard → simulator.** "Sudden crash · RELIANCE" calls `POST /api/market/simulate/crash`. The API checks the
   user and publishes `ScenarioRequested` to `simulation-control` with a fresh correlation id, e.g.
   `scn-crash-105353-reliance`. That id now rides on every event of the chain.
2. **Simulator.** Its consumer applies the scenario: for 8 ticks RELIANCE drifts down ~5.5% on 5x volume. Each tick
   updates `instruments` and `market_data` and is published as `MarketTick` to `market-events` (key `RELIANCE`, so
   ticks of one symbol stay ordered), carrying the scenario's correlation id. Meanwhile the mean-reversion strategy
   buys the dip through the paper OMS (`order-events`), growing its exposure.
3. **Market Intelligence Agent.** For each tick: idempotency check (`event_processing`), then the deterministic
   detector updates its 10-minute window. When the drop crosses 2.5% (MEDIUM) and then 4% (HIGH) it records a
   `market_anomalies` row and starts an **ADK run**: the agent reads the price history (`market:read`) and calls
   `publish_market_anomaly` (`market:write`) with its interpretation, which publishes `MarketAnomalyDetected`.
4. **Risk Analysis Agent.** Consumes the anomaly and immediately re-evaluates every strategy from positions and
   latest prices. The mean-reversion book is now over its INR 10,00,000 exposure limit and its 2.5% drawdown limit.
   For each new or escalated breach an ADK run assesses it and `publish_risk_alert` (`risk:write`) publishes
   `RiskAlert`, with the anomaly's correlation id and `related_anomaly_ids`.
5. **Incident Coordinator: correlation.** Each alert is matched deterministically to an open incident (same
   correlation id, same strategy, or an overlapping symbol). The first creates the incident; the rest join it.
   Market anomaly + exposure breach on the same strategy = **"Critical Market Risk Exposure", CRITICAL**, and the
   policy allows `PAUSE_STRATEGY STRAT-MR-01`. `IncidentCreated` / `IncidentUpdated` go to `incident-events`.
6. **Incident Coordinator: investigation.** Once no alert has arrived for a few seconds, an ADK run reads the
   incident and the strategy, writes the report (`submit_incident_report`), validates the action
   (`propose_action`) and calls `request_action_approval`. **The ADK interrupts the run** before that tool executes
   and checkpoints it. The worker turns the interrupt into a PENDING approval and publishes `ApprovalRequested`.
7. **Human.** The approval appears in the Approval Center. An analyst who clicks Approve gets 403. A risk manager
   approves: the API records the decision and the audit entry and publishes `ApprovalDecided`.
8. **Resume.** The coordinator consumes the decision and calls `Agent.aapprove(...)`. The ADK resumes the run from
   its checkpoint; now `request_action_approval` executes, checks the recorded decision, creates the action and
   publishes `ActionApproved`.
9. **Action Service.** Validates the approval again (APPROVED, human reviewer, unexpired, same action and
   parameters), sets the strategy to PAUSED and publishes `ActionExecuted`. The simulator reads strategy status
   every tick, so the strategy submits nothing more.
10. **Close.** The coordinator consumes `ActionExecuted` and marks the incident MITIGATED. The Event Explorer shows
    the whole chain under one correlation id; the incident page shows the audit trail from the button press to the
    mitigation.

## Event flow

```mermaid
sequenceDiagram
    autonumber
    participant UI as Dashboard
    participant API
    participant SIM as Simulator
    participant MA as Market agent
    participant RA as Risk agent
    participant IC as Coordinator
    participant AS as Action Service
    UI->>API: simulate crash
    API->>SIM: ScenarioRequested (simulation-control)
    SIM->>MA: MarketTick x N (market-events)
    MA->>RA: MarketAnomalyDetected (market-anomalies)
    MA->>IC: MarketAnomalyDetected
    RA->>IC: RiskAlert (risk-alerts)
    IC->>UI: IncidentCreated / Updated (incident-events, via API WebSocket)
    IC->>API: ApprovalRequested (approval-events), ADK run paused
    UI->>API: approve (human)
    API->>IC: ApprovalDecided (approval-events)
    IC->>AS: ActionApproved (action-events), ADK run resumed
    AS->>IC: ActionExecuted (action-events)
    IC->>UI: IncidentMitigated
```

## Reliability

| Failure | What happens | Where |
|---|---|---|
| A handler raises | Retried with exponential back-off (default 3 attempts); attempts persist across restarts | `EventProcessor.process` |
| It keeps failing | Row in `dead_letters`, copy on the `dead-letter` topic, offset committed: the partition is not blocked. Replay from the dashboard lets only that consumer retry | `consumers/base.py`, `/api/events/dead-letters/{id}/replay` |
| Malformed bytes / invalid payload | Dead-lettered at once (retrying cannot help) | same |
| Duplicate delivery | `event_processing` is unique per (consumer, event id): processed once, counted as a duplicate. Business writes are idempotent too (one incident link per alert event, one action per approval, an EXECUTED action never runs again) | `uq_processing_consumer_event`, `incident_alerts.alert_event_id`, `actions.approval_id` |
| Consumer restart / crash | Offsets are committed only after processing, so the group resumes after the last handled event; anything in flight is redelivered and absorbed by idempotency. The market detector rebuilds its window and cooldowns from PostgreSQL | `KafkaEventConsumer`, `MarketAgentWorker.on_start` |
| Agent run fails | The worker publishes the deterministic finding; the event is still processed | each worker |
| Worker dies while an approval waits | The ADK run is checkpointed in SQLite; `aapprove` after restart resumes it | ADK |
| Approval rejected / expired | ADK run answered with reject; nothing executes; incident reopens | `approvals/service.py`, coordinator expiry loop |
| Agent attempts a restricted tool | ADK refuses it at the tool boundary; audit `TOOL_CALL_DENIED` | ADK `Authz` |

The Reliability Lab page drives each of these (inject N failures into a consumer, publish poison messages,
re-publish an event with the same id, replay a dead letter, restart a consumer).

## Security notes (proof of concept)

- Identity is a demo header (`X-User`) checked against the `users` table; roles decide who may approve, execute,
  resolve and inject faults. A production deployment would put the API behind real authentication (the ADK supports
  OIDC and run tokens for the agents themselves; MarketOps runs them autonomously with auth `none`).
- Secrets come from environment variables only; `.env` is git-ignored.
- Paper trading only: the Action Service changes rows in PostgreSQL, nothing else.
