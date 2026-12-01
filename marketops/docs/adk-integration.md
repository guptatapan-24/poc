# ADK integration

MarketOps is built on the ADK in this repository (`src/adk`, version 0.3.1): a governance layer on top of
LangChain **deepagents**. It is not Google's Agent Development Kit. MarketOps consumes it through its public Python API
only, as a path dependency (`marketops/backend/pyproject.toml`: `adk = { path = "../.." }`). The ADK was not modified.

This document records what was verified in the ADK source before any MarketOps code was written (Phase 0), how each
capability is used, and which capabilities are application-level instead.

## 1. What was verified, and where

| Capability | Verified in the ADK source | How MarketOps uses it |
|---|---|---|
| Agent from a TOML file | `Agent.from_file` (`src/adk/agent.py:90`), schema in `src/adk/spec.py` (unknown keys are errors) | Each agent is `Agent.from_file("<agent>/agent.toml", tools=[...], model=..., state_dir=...)` in `app/adk/runtime.py` |
| Async execution | `Agent.arun` (`agent.py:141`) returns a `RunRecord` (status, output, steps, tokens, approvals) | Every agent run is `await agent.arun(text, meta=..., deny=...)` inside an asyncio event consumer |
| Custom tools | Plain functions or LangChain tools; `as_tool` (`src/adk/compile.py:27`) wraps them | Async functions in `app/agents/*/tools.py` |
| Permissions on tools | `@requires` (`src/adk/authz.py:90`); the `Authz` middleware (`src/adk/middleware.py:309`) checks every call with `Authorizer.check_tool` (`authz.py:217`); `deny` wins; a refusal becomes a `ToolMessage` "Permission denied..." plus `authz` and `tool.denied` events | Every tool carries `@requires("<permission>")`; each TOML lists `permissions` and `deny` |
| Per-run narrowing | `arun(..., deny=[...])` (`runner.py` start, `middleware.run_denied`) | Tested in `tests/test_governance.py` |
| What the model sees | `[surface] offered` and `builtin_prompt` (`spec.py:178`) | Each agent is offered only its own tools plus the two sensitive tools (so the refusal can be demonstrated); deepagents' base prompt is off |
| Human approval | `approvals = [...]` in the spec; the `Approvals` middleware calls LangGraph `interrupt()` (`middleware.py:385`) before the tool runs; the run becomes `waiting_approval` with `run.approvals[]` (`runner.py:662`); `Agent.aapprove(run_id, approval_id, "approve"\|"reject", by=, note=)` (`agent.py:157`) resumes it from the checkpoint | The Incident Coordinator's `approvals = ["request_action_approval"]` |
| Checkpoints | `open_checkpointer` (`compile.py:144`): SQLite (`AsyncSqliteSaver`) in the agent's state dir, per turn | Default SQLite, one state dir per agent (`MARKETOPS_ADK_STATE_DIR/<agent>`), a volume in Docker. Approval resumes survive a worker restart |
| Limits and watchdog | `Limits` middleware (`middleware.py:75`), `Runner._watched` (`runner.py:676`), `SelfHeal` retries (`middleware.py:482`) | `[limits] max_steps / max_seconds` per TOML |
| Telemetry | `Telemetry.emit` (`src/adk/telemetry.py:82`) to sinks; per-run event log via `Agent.events(run_id)` (`agent.py:170`); secrets redacted | After each run, `app/adk/runtime.py` summarises the events into `agent_executions.telemetry` (model calls, tool calls, refusals, approval requests/answers) |
| Offline model | `adk.testing.ScriptedModel` (`src/adk/testing.py:32`) drives the real deepagents graph | `app/adk/offline_model.PolicyModel` subclasses it (see section 4) |
| MCP, triggers, swarm, plan-first, sandbox | Present in the ADK | **Not used.** MarketOps agents are triggered by Kafka events, not ADK schedules or webhooks; their tools are in-process functions, not MCP servers |

## 2. Native versus application-level

| Concern | Who owns it |
|---|---|
| Which tools an agent may call, refusal of everything else | **ADK** (native, at the tool boundary) |
| Pausing a run until a person answers, resuming it from a checkpoint | **ADK** (native interrupt + `aapprove`) |
| Step/time limits, model retries, stall watchdog, redaction | **ADK** |
| Per-run telemetry events | **ADK**; the summary table and dashboard are application-level |
| Who may answer an approval (role `risk_manager`), expiry, the approval's exact scope, the audit trail | **Application** (`app/approvals/service.py`) |
| Re-validating the approval before executing anything | **Application** (`app/services/actions.py`, Action Service) |
| Event delivery and persistence | **Redpanda** |
| Idempotency, retries, dead-letter queue, consumer restarts | **Application** (`app/consumers/base.py`) |
| Business state | **PostgreSQL** |

The ADK does not know about Kafka and does not recover Kafka events. A worker that crashes mid-event is recovered by
Redpanda's redelivery plus the application's idempotency; an ADK run that was waiting for approval is recovered by the
ADK's checkpoint.

## 3. The approval workflow, step by step

```mermaid
sequenceDiagram
    participant C as Incident Coordinator (ADK run)
    participant A as ADK Approvals middleware
    participant W as Coordinator worker
    participant API as Approval API
    participant H as Human (risk manager)
    participant S as Action Service
    C->>C: propose_action(...) validates target and policy, creates approval DRAFT
    C->>A: request_action_approval(proposal_id)
    A-->>W: LangGraph interrupt: run status waiting_approval (checkpointed)
    W->>W: approval PENDING (+ adk_run_id, adk_approval_id), ApprovalRequested event
    H->>API: POST /api/approvals/{id}/approve
    API->>API: role check, expiry, record decision, audit, ApprovalDecided event
    W->>A: Agent.aapprove(run_id, approval_id, "approve", by=reviewer)
    A->>C: the tool body runs now: checks the DB decision, creates the action, ActionApproved event
    S->>S: validate approval (status, reviewer, scope, expiry), execute, ActionExecuted event
```

Two design points:

- **Validation happens before a person is asked.** The interrupt fires before a tool body runs, so a single
  "request" tool could not validate its arguments first. `propose_action` (not gated) validates the action, its target
  and the incident's policy; only its `proposal_id` reaches the gated `request_action_approval`.
- **Two independent gates.** The ADK will not run `request_action_approval` without an `approve` answer; the Action
  Service will not execute without an `APPROVED`, human-reviewed, unexpired approval whose action type and parameters
  match exactly. A frontend button cannot bypass either: the approve endpoint only records a decision, and
  `POST /api/actions/{id}/execute` runs the same validation.

A rejection is answered through the same `aapprove(..., "reject")`: the ADK tells the model "a person said no" and the
run ends; nothing is executed. An approval that expires is rejected the same way by the coordinator's expiry loop.

## 4. Offline mode (no API key)

Without `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `ADK_MODEL`, MarketOps uses `PolicyModel`, a subclass of the ADK's
own `ScriptedModel` whose every step is chosen by a rule-based policy per agent (`app/agents/*/offline.py`). It reads
the run's `<facts>` block and the tool results so far, and calls the same tools an LLM is asked to call.

It is not an LLM and is labelled `offline-policy` everywhere (agent registry, execution history, every analysis it
writes). Everything around it is real: the deepagents graph, ADK permission checks, interrupts, checkpoints, limits and
telemetry. Tests use it, so no test makes a paid call. With a key set, `MARKETOPS_LLM_MODE=auto` (the default) switches
to the model the ADK resolves (`model = "high" | "mid" | "low"` per TOML).

**What the LLM is never trusted with.** Every number (price moves, exposure, P&L, drawdown, severity, correlation,
which action the policy allows) is computed by deterministic code before the agent runs and handed to it as facts.
The model interprets, investigates and explains; its structured output is validated with Pydantic in the tool
(`AnomalyAnalysis`, `RiskAssessment`, `IncidentReport`, `ActionProposal`). If a model fails or does not call its
publishing tool, the worker publishes the deterministic finding (`analysis_source = "deterministic_fallback"`), so the
pipeline never depends on the model.

## 5. Demonstrating the permission boundary

Every agent is offered `pause_strategy` and `cancel_order`, which `@requires("action:execute")`. No agent holds that
permission and every TOML also lists it in `deny`. The governance probe (`POST /api/agents/{id}/governance-probe`, or
the button in the Agent Monitor) runs the agent from the same TOML with a scripted adversarial model that calls
`pause_strategy` directly. The ADK refuses it (`agent_denied:action:execute`), the refusal appears in the run's
telemetry and in the audit log (`TOOL_CALL_DENIED`), and the strategy is untouched. `tests/test_governance.py` asserts
this for all four agents.
