# Database design

PostgreSQL 16, SQLAlchemy 2 models in `backend/app/models/entities.py`, two Alembic migrations
(`0001_initial_schema`, `0002_compliance_and_rebalancing`). JSONB is used where the data is a document (event payloads,
metrics, the AI investigation, telemetry summaries), relational columns everywhere else.

```mermaid
erDiagram
    portfolios ||--o{ strategies : has
    strategies ||--o{ positions : holds
    strategies ||--o{ orders : submits
    strategies ||--o{ risk_alerts : raises
    strategies ||--o{ risk_snapshots : tracked_by
    instruments ||--o{ positions : priced_by
    instruments ||--o{ orders : for
    instruments ||--o{ market_data : ticks
    orders ||--o{ executions : filled_by
    orders ||--o{ execution_alerts : about
    incidents ||--o{ incident_alerts : correlates
    incidents ||--o{ approvals : requests
    incidents ||--o{ actions : resolves_with
    approvals ||--o| actions : authorises
    agents ||--o{ agent_executions : runs
    events ||--o{ event_processing : "processed by (event_id)"

    strategies {
        string id PK
        string status
        numeric max_exposure
        float max_drawdown_pct
        numeric capital
    }
    positions {
        int id PK
        string strategy_id FK
        string symbol FK
        int quantity
        numeric avg_price
        numeric realized_pnl
    }
    orders {
        string id PK
        string strategy_id FK
        string symbol FK
        string side
        int quantity
        int filled_quantity
        string status
    }
    incidents {
        string id PK
        string title
        string severity
        string status
        string correlation_id
        jsonb investigation
    }
    incident_alerts {
        int id PK
        string incident_id FK
        string alert_event_id UK
        string alert_kind
    }
    approvals {
        string id PK
        string incident_id FK
        string action_type
        string status
        string reviewer
        string adk_run_id
        string dedupe_key UK
    }
    actions {
        string id PK
        string approval_id FK, UK
        string status
        jsonb result
    }
    events {
        string event_id PK
        string event_type
        string source
        string correlation_id
        jsonb payload
    }
    event_processing {
        bigint id PK
        string consumer
        string event_id
        string status
        int attempts
        int duplicates
    }
    agent_executions {
        bigint id PK
        string agent_id FK
        string adk_run_id
        string status
        jsonb telemetry
    }
```

## Tables

| Table | Purpose | Notable keys and constraints |
|---|---|---|
| `users` | Demo identities and roles (`risk_manager` may approve, `analyst` reads) | unique `username` |
| `agents` | Agent registry: TOML permissions, deny list, approvals, limits, tools, model, status, heartbeat | PK agent id |
| `instruments` | Latest simulated quote per symbol | PK `symbol` |
| `market_data` | Tick history | unique `event_id`; index (symbol, ts) |
| `portfolios` | The paper portfolio | |
| `strategies` | Strategy limits and status (ACTIVE, PAUSED, HALTED) | FK portfolio |
| `positions` | Holdings per strategy and symbol | unique (strategy_id, symbol) |
| `orders` | Simulated orders and their lifecycle | indexes on status, strategy |
| `executions` | Fills | FK order |
| `events` | Every event seen on the broker (Event Explorer) | PK `event_id` (idempotent insert); indexes on (type, ts), correlation id, ts |
| `event_processing` | Idempotency and processing state per consumer | **unique (consumer, event_id)** |
| `dead_letters` | Events a consumer gave up on, with the error | unique (consumer, event_id) |
| `fault_injections` | Reliability-demo switches | |
| `market_anomalies` | Findings and their interpretation | id derived from the triggering event (idempotent) |
| `risk_alerts` | Breaches and their assessment; ACTIVE / SUPERSEDED / CLEARED | FK strategy |
| `execution_alerts` | Execution problems and their assessment | FK order |
| `risk_snapshots` | Equity, exposure, drawdown per strategy over time | index (strategy_id, ts) |
| `incidents` | Incidents: severity, status, findings, policy recommendation, AI investigation | index on status, correlation id |
| `incident_alerts` | Which alert event belongs to which incident | **unique `alert_event_id`**: an alert can never create two incidents |
| `approvals` | Requests and decisions of every kind (incident action, rebalance, compliance sign-off, a PM's activation request), with the role that must decide, linked to the ADK run waiting on them | **unique `dedupe_key`** (incident, action, target); unique (adk_run_id, adk_approval_id) |
| `actions` | Executed actions and results | **unique `approval_id`**: one action per approval |
| `agent_executions` | One row per ADK run: status, steps, tokens, tool calls, refusals, telemetry summary | index (agent_id, started_at), adk_run_id |
| `compliance_settings` | Compliance policy: pre-trade risk switch, live gate, registered algos, order rate, order type, slippage threshold, profile bands | PK key |
| `restricted_securities` | The restricted list | PK symbol |
| `compliance_reviews` | One checkpoint applied to one subject: rule results, outcome, drafted decision note, officer's decision | **unique (checkpoint, subject_type, subject_id)** |
| `rebalance_plans` | A review: viability of every name, picks, targets, trades, suppressed trades with reasons, metrics, explanation | |
| `rebalance_runs` | An approved plan executing: SELLING → BUYING → COMPLETE / BLOCKED, fill ratios, report | unique `plan_id` |
| `audit_logs` | Append-only trail: actor, actor type, action, entity, correlation id, details | indexes on entity, correlation id, ts |

Market ticks are high-volume: the API keeps two hours of them in `events` and `event_processing`, and a day in
`market_data`.
