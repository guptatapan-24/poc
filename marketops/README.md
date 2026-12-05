# MarketOps

**Event-driven multi-agent trading operations and risk intelligence, built on this repository's ADK.**

> Paper trading only. Every price, order, position and P&L figure is **SIMULATED**. Nothing connects to a broker.

A simulated trading desk runs four strategies over a 17-name NSE universe. Six AI agents watch it, each on its own,
connected only through Redpanda topics:

- the **Market Intelligence Agent** spots abnormal price, volume and volatility moves;
- the **Risk Analysis Agent** computes exposure, P&L, drawdown and concentration and flags limit breaches;
- the **Execution Monitoring Agent** watches orders for delays, stalled partial fills, rejections and gateway trouble;
- the **Incident Coordinator** correlates their alerts into incidents, investigates them, and asks a human to approve
  corrective actions;
- the **Compliance Agent** applies three checkpoints (before activation, before each order is released, after
  execution), holds what fails, drafts the decision note and leaves the decision to the compliance officer;
- the **Portfolio Rebalancer** scores the model portfolio's holdings for viability, suggests stock picks, and explains a
  rule-checked rebalance preview that the PM approves before anything trades.

The Compliance and Rebalancing agents follow the *Finflock Agentic Framework v1.1* (section 6.5, authority levels in
6.4); see [docs/agent-design.md](docs/agent-design.md).

A deterministic **Action Service** executes an action only after re-validating the human approval. A React dashboard
shows all of it live.

![Incident with a pending approval](docs/images/guide/17-incident-pending.png)

## Quickstart

```bash
docker compose -f infrastructure/docker-compose.yml up -d --build
```

Open **http://localhost:5173**, wait ~30 seconds, then: Market Monitor → Sudden crash (RELIANCE) → Approval Center →
Approve. Details, development setup (Ubuntu and Windows) and the full walkthrough: [docs/setup-guide.md](docs/setup-guide.md).
Presenting it? [docs/demo-guide.md](docs/demo-guide.md) is a timed script: what to say, what to show, likely questions.

**New to MarketOps?** Read [docs/MarketOps-Guide.pdf](docs/MarketOps-Guide.pdf): a 97-page beginner's guide covering every
component, agent, screen and journey, with analogies, worked examples, diagrams and screenshots.

**LLM:** put `GROQ_API_KEY=...` in `marketops/.env` (copy `.env.example`) and the agents use Groq: the Incident
Coordinator on `openai/gpt-oss-120b`, the other agents on `openai/gpt-oss-20b` (override per tier with `GROQ_MODEL_*`, or
per agent with `AGENT_MODEL_<agent_id>`; see `.env.example`). Anthropic and OpenAI keys work
too. Without any key the agents run in offline mode (below).

## Why the ADK

The agents need governance more than cleverness: an agent that can see a "pause strategy" tool must still be unable
to use it, a sensitive action must wait for a person, and every run must be limited and observable. The ADK provides
exactly that around LangChain deepagents, and MarketOps uses it through its public API without modifying it:

| ADK feature | In MarketOps |
|---|---|
| `Agent.from_file(agent.toml)` | each agent is its own TOML: prompt, model tier, permissions, deny list, approvals, limits, offered tools |
| `@requires` + `permissions` / `deny`, enforced on every tool call | agents read with `*:read` tools and publish with exactly one `*:write` tool; none holds `action:execute` |
| native approval interrupt + `Agent.aapprove` | the coordinator's `request_action_approval` pauses its run until a risk manager answers |
| SQLite checkpoints | a run waiting for approval survives a worker restart |
| limits, watchdog, telemetry | `max_steps` / `max_seconds` per agent; every run's model calls, tool calls and refusals in the Agent Monitor |

What the ADK does **not** do, the application does: Kafka delivery, idempotency, retries, the dead-letter queue, who
may approve, and the second validation before execution. The split is documented in
[docs/adk-integration.md](docs/adk-integration.md), along with what was verified in the ADK source before building.

## Why event-driven

Agents never call each other. Each consumes topics in its own consumer group and publishes its findings, so they can
be deployed, restarted and scaled independently, a slow LLM call never blocks the market feed, and a failing agent
does not take the others down. Every event carries a correlation id from the moment a scenario starts, so one crash
can be followed from the button press to the paused strategy in the Event Explorer. Delivery is at-least-once;
consumers are idempotent, so duplicates and restarts are harmless.

## How the agents work

Each agent follows the same split: **deterministic code decides and measures, the model explains.** Python detects
the anomaly or breach and computes every number; then an ADK run receives those facts, investigates with read tools
and publishes through a validated write tool. If the model fails or never publishes, the deterministic finding is
published anyway. Details per agent: [docs/agent-design.md](docs/agent-design.md).

| Agent | Detects (deterministically) | Publishes |
|---|---|---|
| Market Intelligence | ≥2.5 / 4 / 7% move within 10 min, volume ≥4x median, volatility ≥3x baseline | MarketAnomalyDetected |
| Risk Analysis | exposure over limit (20% over = CRITICAL), drawdown over limit, concentration | RiskAlert |
| Execution Monitoring | order pending past threshold, stalled partial fill, rejection bursts, fill discrepancy | OrderExecutionDelayed, ExecutionAlert |
| Incident Coordinator | correlation of the above; policy: which action is allowed | Incident*, ApprovalRequested, ActionApproved |
| Compliance | rule checks at activation, order release and execution (restricted list, limits, live gate, ...) | ComplianceHold / Cleared / Rejected / Alert |
| Portfolio Rebalancer | viability score per name, picks, drift, engine rules (turnover cap, cash buffer, ...) | HoldingsViabilityAssessed, RebalancePlanProposed |

## How agents communicate

```
simulator ──MarketTick──▶ market-events ──▶ Market agent ──MarketAnomalyDetected──▶ market-anomalies ──┬─▶ Risk agent
          ──Order*──────▶ order-events  ──▶ Execution agent ──▶ execution-alerts ─┐                    │
                                            Risk agent ──RiskAlert──▶ risk-alerts ─┼──▶ Incident Coordinator ◀─┘
                                                                                    │      │ ApprovalRequested
dashboard ──ApprovalDecided──▶ approval-events ─────────────────────────────────────┘      ▼ (ADK run paused)
Incident Coordinator ──ActionApproved──▶ action-events ──▶ Action Service ──ActionExecuted──▶ action-events
```

Thirteen topics (including `compliance-events` and `portfolio-events`), Pydantic event contracts with `event_id`, `event_type`, `timestamp`, `source`, `correlation_id`,
`payload`: [docs/event-schema.md](docs/event-schema.md). Diagrams and the full step-by-step journey of a market
event: [docs/architecture.md](docs/architecture.md).

## How human approval works

1. The coordinator's ADK run calls `propose_action`, which validates the action against the incident and policy,
   then `request_action_approval`. The ADK interrupts the run before that tool executes and checkpoints it.
2. The request appears in the Approval Center with the incident, reason and risk assessment.
3. Only a `risk_manager` may decide (an analyst gets 403). Expired or already-decided requests are refused. Every
   decision is in the audit trail.
4. Approve: the ADK run resumes (`Agent.aapprove`), the tool confirms the recorded decision and queues the action.
   Reject: the run is told "a person said no" and nothing executes.
5. The Action Service validates again (APPROVED, human reviewer, unexpired, identical action and parameters) before
   executing, then publishes `ActionExecuted`; the incident becomes MITIGATED.

## How failures are handled

| Scenario | Handling |
|---|---|
| A handler fails | retried with back-off, 3 attempts by default |
| It keeps failing | moved to the dead-letter queue (topic + table); the partition keeps flowing; replay from the dashboard |
| Malformed or invalid event | dead-lettered immediately |
| Duplicate event | processed once per consumer (`event_processing`), plus idempotent business keys |
| Consumer restart | resumes after its last committed offset; in-flight events are redelivered and absorbed |
| Worker dies while an approval waits | the ADK checkpoint resumes the run after restart |
| Approval rejected or expired | nothing executes; the run is answered; the incident reopens |
| Agent calls a restricted tool | refused by the ADK at the tool boundary, audited as `TOOL_CALL_DENIED` |

Every scenario can be triggered from the **Reliability Lab** page and is covered by the tests.

## LLM mode and the offline fallback

With a key, each agent's ADK run uses the LLM. If a live run fails (rate limit, provider error, a malformed tool
call), the same run is repeated by a second ADK agent from the same TOML that uses the offline policy, so an incident
never stalls on the LLM; its output is labelled `offline-policy (llm fallback)`. Everything the LLM writes is labelled
`llm:<model>`.

Without an API key, each agent's model is a rule-based policy (a subclass of the ADK's own `ScriptedModel`) that
calls the same tools an LLM would, through the real ADK graph: permissions, interrupts, checkpoints and telemetry are
all real. It is labelled `offline-policy` wherever its text appears. The tests use it, so they never make a paid call.

## Repository layout

```
marketops/
├── backend/            FastAPI app, workers, ADK agents, Alembic, tests (uv)
│   ├── app/agents/     one folder per agent: agent.toml, tools.py, offline.py, worker.py
│   ├── app/adk/        the ADK runtime wrapper and the offline policy model
│   ├── app/consumers/  idempotent processor, retries, DLQ, Kafka consumer
│   ├── app/services/   analytics, risk, correlation, actions, Action Service
│   ├── app/simulator/  market model and paper OMS
│   └── tests/          71 tests: unit, database, ADK governance, end to end, compliance, rebalancing, API, Kafka
├── frontend/           React + TypeScript + Vite + Tailwind + Recharts dashboard
├── infrastructure/     docker-compose.yml (whole stack)
├── docs/               architecture, events, agents, ADK integration, database, setup
└── scripts/            demo_crash and reset (Python for every OS, bash for Linux/macOS)
```

## Tests

```bash
cd backend && uv run pytest
```

71 tests: compliance rules and the officer's sign-off, viability and rebalance rules, a full rebalance run; anomaly,
volatility, exposure, drawdown and limit calculations; correlation; event contracts; the seeded
simulator; idempotency, retries, dead letters and fault injection; approval rules and action validation; every agent
refused a trading tool by the ADK; the complete crash scenario through all four agents and the rejection path; API
rules; a Kafka round trip with a consumer restart. See [docs/setup-guide.md](docs/setup-guide.md#tests).

## Limitations

- Identity is a demo header (`X-User`) with roles from the `users` table, not real authentication.
- The simulation compresses time (e.g. an order is "delayed" after 45 s, not 15 minutes; configurable).
- One partition consumer per agent type is enough here; horizontal scaling would work per partition but was not load
  tested.
- **Live LLM mode (Groq) has not been run against Groq by the author.** The wiring is the ADK's own OpenAI-compatible
  provider, and a failed live run falls back to the offline policy, but prompts may need tuning for a given model.
  Groq's free tier has low per-minute and per-day token limits: expect some runs to show "(offline fallback)" under
  load.
