# MarketOps: presenter's guide

A 30-35 minute walkthrough for a technical audience: what to say, what to show, in what order, and how to answer
the likely questions. Timings are approximate; sections 6-8 can be shortened.

| # | Section | Time |
|---|---|---|
| 0 | Preparation (before the meeting) | - |
| 1 | The one-line pitch | 1 min |
| 2 | The problem and the approach | 2 min |
| 3 | Architecture | 4 min |
| 4 | The ADK and agent configuration | 5 min |
| 5 | Live demo: a market crash, end to end | 10 min |
| 6 | Governance: an agent that tries to trade | 2 min |
| 7 | Reliability: failures, duplicates, dead letters | 4 min |
| 8 | Execution monitoring: gateway failure (optional) | 2 min |
| 8a | Compliance Agent: holds, sign-off, activation, record pack | 5 min |
| 8b | Portfolio Rebalancer: viability, picks, approval, phased run | 5 min |
| 9 | Engineering quality | 2 min |
| 10 | Limitations and next steps | 2 min |
| 11 | Questions you are likely to get | - |

---

## 0. Preparation

Ten minutes before:

1. Start from a clean state (this deletes the data, so the demo strategy is ACTIVE again):

```bash
docker compose -f infrastructure/docker-compose.yml down -v
```

```bash
docker compose -f infrastructure/docker-compose.yml up -d
```

2. Wait at least **60 seconds** (the market detector needs a price window), then check
   `curl localhost:8000/api/health` shows `"llm_mode":"live"`.
3. Open these browser tabs:
   - http://localhost:5173 (dashboard: Overview)
   - http://localhost:5173/agents (Agent Monitor)
   - `docs/architecture.md` on GitHub (renders the diagrams) or in your editor
4. Open `backend/app/agents/incident_agent/agent.toml` and `backend/app/agents/risk_agent/agent.toml` in your editor.
5. Set "Acting as" (top right of the dashboard) to **Operations Lead**.
6. Optional: a terminal in `backend/` for `uv run pytest` (about 20 seconds).

Do **not** trigger anything before the meeting: the crash is the story.

---

## 1. The one-line pitch (1 min)

> "MarketOps is a working proof of concept of AI agents running trading operations safely. Four independent agents
> watch a simulated trading desk, detect market, risk and execution problems, investigate them together, and
> recommend corrective actions, but nothing sensitive happens without a human approval, and every step is
> observable and audited. It's built on our ADK, so the governance is enforced by the framework, not by prompts."

Say early: **"Everything is simulated: paper trading, no broker connection anywhere."**

---

## 2. The problem and the approach (2 min)

**Say:**

- In trading operations, problems arrive as many small signals from different places: a price move, a limit breach,
  stuck orders. Someone has to notice them, connect them, decide, and act, quickly and with an audit trail.
- AI agents are good at investigating and explaining, but you can't let an LLM compute risk figures or pause a
  strategy on its own.
- So the POC makes three design decisions:
  1. **Deterministic code measures and decides what is wrong; the LLM interprets and explains.** Every number
     (price move, exposure, drawdown, severity) is computed in Python before the agent runs.
  2. **Agents never call each other.** They communicate only through events on Kafka (Redpanda), so they are
     independent, restartable and observable.
  3. **The ADK governs every agent.** Permissions are enforced at the tool boundary, and sensitive actions go
     through the ADK's native human-approval interrupt.

---

## 3. Architecture (4 min)

**Show:** the component diagram in `docs/architecture.md`.

**Say, walking the diagram top to bottom:**

- **Simulator**: generates prices for 8 NSE stocks (RELIANCE, TCS, INFY...) and runs a paper order-management system
  for three strategies: orders, partial fills, rejections, stuck orders. Seedable, so it's reproducible.
- **Four ADK agents**, each its own process with its own Kafka consumer group:
  - Market Intelligence: abnormal price, volume and volatility moves.
  - Risk Analysis: exposure, P&L, drawdown, concentration against each strategy's limits.
  - Execution Monitoring: delayed orders, stalled partial fills, rejection bursts, gateway failure.
  - Incident Coordinator: correlates the others' alerts into incidents, investigates, requests approval.
- **Action Service**: deterministic, not an LLM. The only component that can change trading state, and only after
  re-validating the human approval.
- **11 Kafka topics** (market-events, market-anomalies, risk-alerts, order-events, execution-alerts,
  incident-events, approval-events, action-events, plus control, commands and dead-letter).
- **PostgreSQL** for business state and the audit trail; **FastAPI** for the REST API and WebSocket; **React**
  dashboard.

**Key line:** "Clear separation of responsibilities: the ADK governs what an agent may do inside a run; Redpanda
delivers events; the application handles idempotency, retries and approval rules; PostgreSQL holds state."

---

## 4. The ADK and agent configuration (5 min)

**Show:** `incident_agent/agent.toml` in the editor.

**Say, pointing at each block:**

```toml
name = "incident_coordinator"
model = "high"                       # tier: with Groq this is llama-3.3-70b-versatile
prompt = """..."""                   # role and protocol; no numbers, the facts come from code
permissions = ["incident:read", "incident:write", "portfolio:read", "market:read", "risk:read",
               "orders:read", "execution:read", "approval:request"]
deny = ["action:execute", "orders:write"]       # deny always wins
approvals = ["request_action_approval"]         # the ADK pauses the run here until a human answers

[limits]
max_steps = 20                       # model calls per run
max_seconds = 180

[surface]
offered = [...]                      # the only tools the model sees
```

- "Each agent is created with `Agent.from_file()` on its own TOML. This file *is* the agent's governance."
- "`permissions` is the most it can ever do. Every tool in Python carries `@requires(...)`, and the ADK checks it on
  **every tool call**, not in the prompt."
- "`approvals` is the ADK's native human-in-the-loop: when the agent calls that tool, the ADK interrupts the run,
  checkpoints it to SQLite, and only continues when someone calls `Agent.aapprove()`. It survives a restart."
- "`limits` bound cost and runaway behaviour."

**Show:** the risk agent TOML for contrast: it can read portfolio and market data and write risk alerts, nothing else.

| Agent | Model tier (Groq) | Can do | Explicitly denied |
|---|---|---|---|
| Market Intelligence | mid (llama-3.1-8b-instant) | market:read, market:write | action:execute, orders:write |
| Risk Analysis | mid (llama-3.1-8b-instant) | portfolio:read, market:read, risk:read, risk:write | action:execute, orders:write |
| Execution Monitoring | low (llama-3.1-8b-instant) | orders:read, execution:read, execution:write | action:execute, orders:write |
| Incident Coordinator | high (llama-3.3-70b-versatile) | reads + incident:write + approval:request | action:execute, orders:write |
| Action Service | no LLM | action:execute (after approval validation) | - |

**Show:** dashboard → **Agent Monitor** → click **Incident Coordinator**.
Point at: the model ("openai:llama-3.3-70b-versatile · fallback: offline policy"; Groq is reached through the ADK's
OpenAI-compatible provider), the green permission chips, the red
deny chips, "Human approval required for request_action_approval", and the **Tools** table where `pause_strategy`
and `cancel_order` show **blocked**. "The UI reads this straight from the TOML: nothing is hand-maintained."

---

## 5. Live demo: a market crash, end to end (10 min)

This is the scenario from the brief: a 5% crash in RELIANCE, all the way to a paused strategy.

**Step 1: the calm state.** Dashboard → **Overview**.
- Point at: SIMULATED badge, "Market feed live", "Event stream", "Agent model: LLM", the KPI tiles (portfolio value,
  daily P&L, 3/3 active strategies, 0 incidents), and the four charts.
- Say: "Three strategies are trading; all agents are healthy." If a small "Delayed Order Execution" incident is
  already there, use it: "the simulator occasionally leaves an order stuck at the venue, and the execution agent
  caught it on its own."

**Step 2: the setup.** **Risk Monitor**.
- Point at **Large-Cap Mean Reversion**: gross exposure about ₹9.2 L against a ₹10 L limit.
- Say: "This strategy buys dips. It's close to its limit. Watch what happens when RELIANCE crashes."

**Step 3: trigger the crash.** **Market Monitor** → symbol **RELIANCE** → **Sudden crash · RELIANCE**.
- Say: "This publishes a ScenarioRequested event with a correlation id. Every event from here on carries it."
- Watch the RELIANCE row turn red and the chart fall about 5.5% over 8 seconds; the scenario column says "crash".

**Step 4: the market agent.** Scroll to **Market anomalies** (about 5-15 seconds).
- Point at: "Unusual downward price movement of -4.x% within 10 minutes", severity HIGH, the interpretation text and
  "Likely drivers", and **analysis: llm:llama-3.1-8b-instant**.
- Say: "The −4% was computed by code; the LLM wrote the interpretation. If the LLM had failed, the label would say
  offline fallback, and the anomaly would still be published."

**Step 5: the risk agent.** **Risk Monitor**.
- Point at: Mean Reversion now red: exposure **BREACH** (it kept buying the dip), drawdown **BREACH**; the risk
  alerts on the right: "Gross exposure INR 11.x L exceeds the limit of INR 10 L by ..." with the LLM's assessment and
  recommended mitigation.
- Say: "Exposure, drawdown and severity are deterministic. The agent explains which position drives it and links the
  market anomaly."

**Step 6: the coordinator.** **Incident Center** → open **Critical Market Risk Exposure** (CRITICAL).
- Point at:
  - the **approval card** at the top: PAUSE STRATEGY STRAT-MR-01, requested by incident_coordinator, "ADK run ... is
    paused on this request", reason and risk assessment;
  - **Investigation**: summary, root cause, impact, findings, written by the 70B model;
  - **Correlated alerts**: market anomalies and risk alerts from two different agents in one incident;
  - **Audit trail** on the right.
- Say: "Two agents raised alerts independently. The coordinator correlated them into one CRITICAL incident, wrote
  the investigation, and asked to pause the strategy. Right now its ADK run is literally paused, checkpointed, waiting
  for a person."

**Step 7: the wrong person approves.** Top right **Acting as → Market Analyst (read only)** → **Approval Center** →
**Approve**.
- Show the red message: "analyst (analyst) may not decide approvals."
- Say: "Role check at the API. The frontend can't bypass it, and the attempt is audited."

**Step 8: the right person approves.** **Acting as → Operations Lead** → type a note → **Approve**.
- Say while it runs: "The decision is recorded and published as an event. The coordinator consumes it and calls the
  ADK's `aapprove`; the paused run resumes and queues the action. The Action Service then validates the approval
  again (approved, human reviewer, not expired, exactly the approved action) and executes."

**Step 9: the result.**
- **Approval Center**: decision history (APPROVED by ops.lead, your note) and executed action (PAUSE_STRATEGY,
  EXECUTED, status ACTIVE → PAUSED).
- **Risk Monitor**: Mean Reversion shows **PAUSED**; it submits no new orders.
- Back to the incident: status **MITIGATED**; read the audit trail top to bottom: scenario → anomaly → incident
  created → risk alerts linked → investigation → report → action proposed → approval requested → approved →
  action queued → action executed → incident mitigated.

**Step 10: one causal chain.** On the incident page click **Events for this chain** (Event Explorer).
- Point at: every event with the same correlation id; for each, the **producer** and every **consumer** with
  PROCESSED. Click a row to show the full JSON envelope (event_id, correlation_id, causation_id, payload).
- Say: "This is the event-driven part made visible: who produced what, who consumed it, and whether it succeeded."

**Step 11: the agents' side.** **Agent Monitor** → **Incident Coordinator** → open the latest runs.
- Point at: the run that ended **RESUMED** (it waited for approval), the **approval approve** run, and in the
  telemetry: model calls with tokens and latency, each tool call, `approval.requested` / `approval.answered`.

---

## 6. Governance: an agent that tries to trade (2 min)

**Show:** **Agent Monitor** → **Risk Analysis Agent** → **Governance probe**. Open the newest run.

**Say:** "This runs the risk agent from the same TOML, but with a scripted model that behaves like a compromised LLM:
it tries to call `pause_strategy` directly."

Point at: the red **tool.denied** row, reason **agent_denied:action:execute**, the final output "Permission denied",
and the denied-calls counter. Then **Reliability Lab** → **Refused tool calls** shows the audit entry.

**Key line:** "The model saw the tool and tried it. The ADK refused it at the tool boundary. Prompts are guidance;
permissions are enforcement."

---

## 7. Reliability: failures, duplicates, dead letters (4 min)

**Say first:** "Kafka gives at-least-once delivery, so duplicates and redeliveries are normal. Every consumer is
idempotent and failures are bounded."

Dashboard → **Reliability Lab**:

1. **Retry, then dead-letter.** Consumer **incident_coordinator**, Failures **3** → **Inject**. Then **Market
   Monitor** → choose **TCS** in the symbol selector → **Volume spike · TCS**. Back in Reliability Lab:
   - **Consumers**: incident_coordinator shows 2 retries and 1 dead-lettered;
   - **Dead-letter queue**: the event, its error, 3 attempts;
   - click **Replay**: only that consumer processes it again.
   - Say: "Three attempts with back-off, then the dead-letter queue. The partition is never blocked, and nothing is
     lost."
2. **Poison message.** **Publish malformed bytes to risk-alerts**: it goes straight to the dead-letter queue, and no
   service crashes.
3. **Duplicate.** **Re-publish the latest alert with the same event id**: the consumer counters show **+1
   duplicates skipped**; no second incident, no second action. In the Event Explorer the event shows "+1 dup".
4. **Consumer restart** (optional): in a terminal, `docker restart marketops-risk-agent-1`, then trigger another
   scenario. "It rejoins its consumer group and resumes from its last committed offset."

| Failure | Handling |
|---|---|
| Handler fails | retried with back-off, 3 attempts |
| Keeps failing | dead-letter topic + table, replayable |
| Malformed / invalid event | dead-lettered immediately |
| Duplicate | processed once per consumer, idempotent business keys |
| Consumer restart | resumes after the last committed offset |
| Worker dies during an approval | ADK checkpoint resumes the run |
| LLM fails or is rate limited | the same run falls back to the offline policy, labelled |
| Agent attempts a restricted tool | refused by the ADK, audited |

---

## 8. Execution monitoring: gateway failure (optional, 2 min)

**Market Monitor** → **Gateway failure**. Wait about 60 seconds.
- **Execution Monitor**: orders stuck in PENDING with a growing delay (amber), rejections with GATEWAY_TIMEOUT, the
  rejection rate rising; execution alerts on the right.
- **Incident Center**: "Trading Gateway Degradation" groups the delayed orders as symptoms.
- Click **Gateway recovery** afterwards.

Say: "Same pattern, different domain: deterministic detection, an agent explanation, one correlated incident."

---

## 8a. Compliance Agent (5 min)

**Say:** "This is the Compliance Agent from our Agentic Framework document, section 6.5: three checkpoints, one human
sign-off. It holds what fails and drafts the decision note; the compliance officer decides."

1. **Compliance Center**: the three checkpoint tiles (before activation, before each order release, after execution)
   with counts. "Every order on the desk passes through the pre-release checkpoint; the venue never sees an order
   compliance hasn't cleared."
2. **Restricted list**: switch "Acting as" to **Compliance Officer**, add **SBIN** with a reason. Within about a
   minute the banking strategy submits an SBIN order and it is **HELD**.
3. A sign-off card appears: the failed rule with its basis, the drafted rationale and the agent's **suggested
   outcome**. Switch to **Operations Lead** and press Sign off: refused ("it needs the compliance officer").
   "Separation of duties: the PM can't clear their own compliance hold."
4. As **Compliance Officer**, reject it with a reason. The order is rejected (`COMPLIANCE:RESTRICTED_LIST`).
5. **Activation**: Risk Monitor → Large-Cap Mean Reversion → "Change limits / mode" → exposure limit 15 (₹ L) →
   Request. Compliance holds it: 100% of capital exceeds the Moderate profile's 90% band. The officer can override
   with a reason; then the Action Service applies it.
6. Request **LIVE** on another strategy: rejected immediately (live gate off, algo not registered). "Hard rules have
   no override."
7. **Poor fills** (Market Monitor) for a minute: surveillance findings appear as FLAGGED. Click **Normal fills**.
8. Download a **record pack** (the download icon on any review): evidence, approvals, the audit trail and the AI-use
   log in one file.

## 8b. Portfolio Rebalancer (5 min)

**Say:** "The Rebalancing Agent from the framework, extended with holdings viability and stock picks. It never invents
trades: code scores and builds the preview; the agent explains it; the PM approves; the OMS runs it."

1. **Portfolio Rebalancer**: about a minute after start the first scheduled review has run. Holdings viability shows
   each name's score, band and the five components; **WIPRO** and **ASIANPAINT** are **WEAK** (shrinking earnings,
   rich valuation). "Neutral bands, not buy/sell labels: that's the framework's research-label guidance."
2. **Candidates not held**: the suggested picks are highlighted (STRONG, not restricted, at most two per sector).
3. **Latest plan**: the explanation, the trades (sells first), and **suppressed trades with the rule that suppressed
   them** (drift below band, turnover cap, cash buffer). The weights chart shows before and after.
4. Approve the rebalance card as **Operations Lead**. Watch **Rebalance runs**: sells go out, then buys only once the
   sells reach a 0.95 fill ratio, every order cleared by compliance, then COMPLETE with the agent's report.
5. Optional: restrict a pick before approving, and the run ends BLOCKED with the agent explaining which stage failed
   and the next step. Or record a **Deposit**, which triggers a fresh review that deploys the cash.

## 9. Engineering quality (2 min)

**Say / show:**

- **71 automated tests** (`uv run pytest`, about 20 seconds): calculations, correlation, event contracts, idempotency,
  retries, dead letters, approval rules, the ADK refusing every agent a trading tool, the complete crash scenario
  through all four agents, API rules, and a real Kafka round trip with a consumer restart. Tests use the offline
  policy model, so no paid LLM calls.
- The tests found four real bugs that were fixed (for example, a refused approval attempt wasn't being audited, and
  a duplicate approval event would have been dead-lettered).
- **One command** starts all ten containers; **documentation** in `docs/`: architecture with diagrams, event schema,
  agent design, ADK integration (with the exact ADK source lines verified before building), database ER diagram,
  setup guide.
- The ADK itself was **not modified**; MarketOps consumes it through its public API.

---

## 10. Limitations and next steps (2 min)

Be upfront; it builds trust.

- **Simulation only**, and time is compressed (an order counts as delayed after 45 s, not 15 minutes;
  configurable).
- **Demo identity**: users are chosen with a header, not real authentication. Next step: SSO/OIDC on the API.
- **Groq free tier** has low token limits; under load some runs show "(offline fallback)". A paid tier or another
  provider removes that.
- **Scale**: one consumer per agent type; partitions allow horizontal scaling, but it isn't load-tested.
- Natural next steps: real market-data feed in read-only mode, more actions (reduce position, hedge), approval
  policies by severity (two approvers for an emergency stop), an evaluation set for agent output quality, alerting
  to Slack or email.

---

## 11. Questions you are likely to get

**"Why not let the LLM decide everything?"**
LLMs are unreliable at arithmetic and not auditable. Here code computes every figure and decides what's wrong and
which action policy allows; the LLM investigates and explains. The model can't change a number or pick an action
outside policy: `propose_action` validates the target and the incident before a human ever sees it.

**"What if the LLM hallucinates or fails?"**
Its output is validated with Pydantic in the tool; invalid output is rejected back to the model. If the run fails
or never publishes, the deterministic finding is published anyway, or the run is repeated on the offline policy,
labelled as such.

**"Can an agent bypass approval?"**
No, twice over: the ADK won't run `request_action_approval` without an approve answer, and no agent holds
`action:execute`. The Action Service independently checks the approval is APPROVED, by a human, unexpired, and for
exactly that action and parameters.

**"What exactly does the ADK give you here, versus your own code?"**
ADK: agent definition from TOML, permission enforcement on every tool call, the approval interrupt with checkpointed
resume, limits, telemetry. Application: Kafka, idempotency, retries, dead letters, correlation, who may approve.
See `docs/adk-integration.md`.

**"Why Kafka / event-driven rather than one orchestrator?"**
Independence: an agent can be restarted, scaled or replaced without touching the others; a slow LLM call doesn't
block the market feed; every interaction is a recorded event you can replay and audit.

**"Exactly-once?"**
Not assumed. At-least-once delivery plus idempotent consumers: a per-consumer processed-events table and unique
business keys (one incident link per alert, one action per approval).

**"What happens if a service crashes mid-approval?"**
The ADK run is checkpointed in SQLite; when the approval arrives after a restart, `aapprove` resumes it from the
checkpoint. Kafka redelivers anything uncommitted, and idempotency absorbs it.

**"How much does it cost to run?"**
Only incidents and alerts trigger LLM runs, not every tick. A crash costs a handful of runs; the coordinator uses the
larger model, the frequent agents the small one. The ADK records tokens per run (visible in the Agent Monitor).

**"Could this touch a real account?"**
No. There is no broker integration in the code; the Action Service only changes rows in the simulation database.

---

## If something goes wrong live

- **No approval appears after a minute**: check Incident Center; if the incident is there but OPEN, check Agent
  Monitor for a failed coordinator run. Fallback: show a previous incident, or run `uv run python
  ../scripts/demo_crash.py` from `backend/`.
- **The strategy was already PAUSED** (you rehearsed and didn't reset): do the reset in section 0.
- **Runs say "(offline fallback)"**: Groq rate limits. Use it as a talking point: "the pipeline keeps working
  without the LLM, and it tells you."
- **Market feed stopped**: Market Monitor → **Start feed**.
