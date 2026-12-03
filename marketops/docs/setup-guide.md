# Setup guide

Two ways to run MarketOps: everything in Docker (simplest), or the infrastructure in Docker and the Python services
and dashboard on your machine (best for development). Commands are run from the `marketops/` folder unless stated.

## A. Everything in Docker

Needs Docker with the compose plugin (Docker Desktop on Windows/macOS).

```bash
docker compose -f infrastructure/docker-compose.yml up -d --build
```

The first build takes a few minutes. Then open the dashboard at http://localhost:5173 (API docs at
http://localhost:8000/docs). Wait about 30 seconds for the market detector to build up price history, then follow
[the demo](#the-demo).

Logs of one service, and stopping everything (`-v` also deletes the database and agent checkpoints):

```bash
docker compose -f infrastructure/docker-compose.yml logs -f incident-coordinator
```

```bash
docker compose -f infrastructure/docker-compose.yml down -v
```

To use an LLM instead of offline mode, create `marketops/.env` from `.env.example` with your key before `up`.

**Behind a corporate TLS-intercepting proxy**, the image builds need its CA certificate. Build with BuildKit secrets
(nothing is stored in the images):

```bash
docker build --secret id=extra_ca,src=/path/to/proxy-ca.pem -t marketops-backend -f backend/Dockerfile ..
```

```bash
docker build --secret id=extra_ca,src=/path/to/proxy-ca.pem -t marketops-dashboard frontend
```

Then `docker compose -f infrastructure/docker-compose.yml up -d --no-build`.

**Upgrading an existing installation** (to the version with the Compliance Agent and Portfolio Rebalancer): rebuild
and start as above; the `migrate` service applies migration `0002`, and start-up seeds the new instruments, the model
portfolio and the compliance policy. To start completely fresh instead, `down -v` first.

## B. Development: services on the host

Needs Docker, Python 3.13 and [uv](https://docs.astral.sh/uv/), Node 20+ for the dashboard.

Ubuntu, one time:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows PowerShell, one time:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

1. Infrastructure only (stop a local PostgreSQL first if one uses port 5432):

```bash
docker compose -f infrastructure/docker-compose.yml up -d redpanda postgres
```

2. Configuration, dependencies, schema (each line separately on Windows PowerShell 5.1, which has no `&&`):

```bash
cp .env.example .env
```

```bash
cd backend
```

```bash
uv sync
```

```bash
uv run alembic upgrade head
```

3. Three terminals. In `backend/`, all workers in one process, then the API:

```bash
uv run python -m app.workers all
```

```bash
uv run uvicorn app.main:app --port 8000
```

In `frontend/`:

```bash
npm install
```

```bash
npm run dev
```

Open http://localhost:5173. A single worker can also run alone, as in Docker:
`uv run python -m app.workers risk-agent` (simulator, market-agent, risk-agent, execution-agent,
incident-coordinator, action-service).

To start again from a clean state, stop the services, then in `backend/`:

```bash
uv run python ../scripts/reset.py
```

## The demo

In the dashboard:

1. **Overview**: the header shows "Market feed live", "Event stream", and the agent model (offline policy or LLM).
2. **Market Monitor** → pick RELIANCE → **Sudden crash**. Watch the price fall and the anomalies appear.
3. **Risk Monitor**: the Large-Cap Mean Reversion strategy goes over its exposure and drawdown limits.
4. **Incident Center**: one CRITICAL incident, "Critical Market Risk Exposure", with the investigation.
5. **Approval Center**: the request to pause STRAT-MR-01. Switch "Acting as" to *Market Analyst* and press Approve:
   refused. Switch to *Operations Lead* and approve.
6. The strategy shows PAUSED (Risk Monitor), the incident MITIGATED, and its page shows the audit trail.
7. **Event Explorer**: click the incident's correlation id to see every event of the chain, its producer and each
   consumer's processing status.
8. **Agent Monitor** → any agent → **Governance probe**: the agent's model tries to pause a strategy directly and
   the ADK refuses it (red row in its execution telemetry).
9. **Reliability Lab**: inject failures, send poison messages, replay duplicates and dead letters.

Or from a terminal, against a running stack (in `backend/`):

```bash
uv run python ../scripts/demo_crash.py
```

## Tests

In `backend/`. Pure unit tests need nothing; database tests use a separate database (`TEST_DATABASE_URL`, default
`marketops_test` on the compose PostgreSQL) and Kafka tests the compose Redpanda. Tests that cannot reach their
infrastructure are skipped, not failed. No test calls an LLM.

```bash
docker compose -f ../infrastructure/docker-compose.yml exec postgres createdb -U marketops marketops_test
```

```bash
uv run pytest
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | local `marketops` | PostgreSQL (asyncpg URL) |
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:19092` | Redpanda / Kafka |
| `MARKETOPS_LLM_MODE` | `auto` | `offline`, `live`, or `auto` (live when a key is set) |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `ADK_MODEL` | unset | Read by the ADK; `ADK_MODEL_HIGH/MID/LOW` pin per tier |
| `SIM_SEED` | `42` | Reproducible simulation (empty for random) |
| `SIM_TICK_SECONDS` | `1` | Market tick interval |
| `EXECUTION_DELAY_SECONDS` | `45` | When a working order counts as delayed (15 min in production) |
| `APPROVAL_TTL_MINUTES` | `60` | When a pending approval expires |
| `CONSUMER_MAX_ATTEMPTS` | `3` | Attempts before dead-lettering |

## Troubleshooting

- **The demo finds no approval**: the strategy may already be PAUSED from an earlier run (reset), or the services
  were started less than ~30 s before the crash.
- **"connection refused" on 5432 or 19092**: the infrastructure is not up, or another PostgreSQL holds the port.
- **Dashboard shows "Event stream offline"**: the API is not running, or the dev server's proxy cannot reach port 8000.
- **`.sh` scripts on Windows**: use the `.py` equivalents in `scripts/`.
