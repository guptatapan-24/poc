# MarketOps (work in progress)

Event-driven, multi-agent trading operations and risk intelligence, built on this repository's ADK.
**Paper trading only. Every price, order and position is SIMULATED; nothing connects to a broker.**

Status: the backend runs end to end. The React dashboard, the full Docker packaging, the test suite and the
architecture docs are still to come.

## What runs today

| Service | Process | What it does |
|---|---|---|
| Simulator | `simulator` | Market data (8 NSE symbols, seedable) + paper OMS: orders, partial fills, rejections, stuck orders |
| Market Intelligence Agent | `market-agent` | Deterministic anomaly detection → ADK run interprets → `MarketAnomalyDetected` |
| Risk Analysis Agent | `risk-agent` | Deterministic exposure / drawdown / concentration → ADK run assesses → `RiskAlert` |
| Execution Monitoring Agent | `execution-agent` | Delays, stalled partial fills, gateway degradation → `OrderExecutionDelayed` / `ExecutionAlert` |
| Incident Coordinator | `incident-coordinator` | Correlates alerts into incidents, investigates, requests approval through the ADK's native interrupt |
| Action Service | `action-service` | Validates the human approval, then executes (pause strategy, cancel order, ...) |
| API | `uvicorn app.main:app` | 40 REST endpoints + `/ws` WebSocket + event recorder |

Each agent is `adk.Agent.from_file(<its agent.toml>)` (see `backend/app/agents/*/agent.toml`). Agents only talk
through Redpanda topics.

## Quickstart

Needs Docker, Python 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
docker compose -f infrastructure/docker-compose.yml up -d
```

```bash
cp .env.example .env
```

```bash
cd backend && uv sync && uv run alembic upgrade head
```

Then, in two terminals from `backend/`:

```bash
uv run python -m app.workers all
```

```bash
uv run uvicorn app.main:app --port 8000
```

Give it ~30 seconds to warm up (the detector needs a price window), then run the demo:

```bash
./scripts/demo_crash.sh
```

API docs: http://localhost:8000/docs. Start over with `./scripts/reset.sh` (stop the services first).

### No API key? Offline mode

Without `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `ADK_MODEL`, agents run in **offline mode**: a deterministic
rule-based policy model (a subclass of the ADK's own `ScriptedModel`) drives the *real* ADK graph. Permissions,
approval interrupts, checkpoints, limits and telemetry are all real; only the wording and tool choice are rule-based,
and it is labelled `offline-policy` everywhere. Set a key (and `MARKETOPS_LLM_MODE=live` or `auto`) for an LLM.

## Things to try

Users (demo header `X-User`): `ops.lead` and `risk.manager` may approve; `analyst` is read-only.

```bash
curl -X POST localhost:8000/api/market/simulate/crash -H 'X-User: ops.lead' -H 'content-type: application/json' -d '{"symbol":"RELIANCE"}'
```

Other scenarios: `normal`, `volume-spike`, `high-volatility`, `downtrend`, `recovery`, `gateway-failure`,
`gateway-recovery`, `start`, `stop`.

Governance: make an agent's model try to pause a strategy directly; the ADK refuses it at the tool boundary.

```bash
curl -X POST localhost:8000/api/agents/risk_agent/governance-probe -H 'X-User: ops.lead'
```

```bash
curl 'localhost:8000/api/audit?action=TOOL_CALL_DENIED'
```

Reliability: inject 3 failures into the coordinator (it retries, then dead-letters), replay a duplicate event,
publish a poison message.

```bash
curl -X POST localhost:8000/api/system/faults -H 'X-User: ops.lead' -H 'content-type: application/json' -d '{"consumer":"incident_coordinator","count":1}'
```

```bash
curl -X POST localhost:8000/api/system/poison -H 'X-User: ops.lead' -H 'content-type: application/json' -d '{"topic":"risk-alerts","kind":"malformed"}'
```

```bash
curl localhost:8000/api/events/dead-letters
```

```bash
curl localhost:8000/api/system/consumers
```

## Who does what

- **ADK**: agent definition (TOML), tool permissions (`@requires`, `deny`), the human-approval interrupt and resume
  (`approvals`, `Agent.aapprove`), SQLite checkpoints, limits, telemetry.
- **Redpanda**: event persistence and delivery (at-least-once).
- **Application**: idempotent consumers (`event_processing` table), retries, dead-letter queue, correlation,
  approval business rules (who may approve, expiry, scope), and the Action Service's re-validation.
- **PostgreSQL**: business state and the audit trail.
