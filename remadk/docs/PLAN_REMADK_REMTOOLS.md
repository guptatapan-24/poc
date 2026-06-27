# RemADK + RemTools — A Generic Agent Framework (LangGraph-based), Modeled on VibeCoder's Runtime

## Context

VibeCoder's agent runtime (`backend/apps/commons_new/`) is a small, proven, hand-written
observe→act→observe loop. It works but is Django-coupled and missing the operational edges a
fleet of agents needs: durable checkpoint, OTel observability, history compaction, prompt
caching, episodic/learning memory, auto-skill generation, eval, and a standard MCP/streaming
surface.

Goal: extract the *ideas* of that runtime into **two standalone, pip-installable Python
packages with ZERO Django dependency**, built **on LangGraph**:

1. **RemADK** — the core framework. Everything an agent needs by default: loop, single-root
   Master + sub-agents, 3-layer memory (short/long/episodic) + learning loop, auto-skill
   generation (agentskills.io-compatible), MCP, streaming, OTel observability, durable
   checkpoint/resume, history compaction, prompt caching, cron scheduling, agent activity
   records, batch/parallel runs, generic LLM credential layer (`REM_AI_*`), vision/image
   config-gated capability, OpenRouter support.
2. **RemTools** — a *separate, optional* tools package. Heavy/abusable capabilities the user
   opts into per agent: browser automation (Playwright), SSH remote exec, folder-bound sandbox
   code execution, Docker-hardened runner, file diff/move. Not core, not auto-wired. Install
   only when needed.

Any future agent is built by **configuration, not from scratch**, with a **single root Master**
always present and everything else as sub-agents.

**Locked decisions (user-approved across the design conversation):**
1. **Packaging:** two top-level standalone packages — `remadk/` (core) and `remtools/` (optional
   tools), both pip-installable, zero Django dep. *(Intentionally top-level dirs — normally
   forbidden by CLAUDE.md, but justified for reusable framework packages; user chose this.)*
2. **Substrate:** build ON LangGraph — `create_react_agent`-style graph + `PostgresSaver`
   checkpointer + `langgraph-supervisor`. The proven self-heal loop becomes a node/subgraph.
3. **Credentials:** RemADK ships its own standalone resolver (`REM_AI_*` env + auto model
   listing + provider switch + OpenRouter) with a pluggable `CredentialResolver` hook.
4. **Env prefix:** `REM_AI_*` canonical.
5. **Single-root Master invariant:** only `Master(...)` is a top-level runtime; `Agent(...)` is a
   sub-agent and cannot be a root.
6. **Language:** Python only for now (architecture leaves room for future JS/TS ports; not built).
7. **AI transparency rule:** for every capability, the build status is explicit — **WILL BUILD
   (core)**, **OPTIONAL (RemTools)**, **CONFIG FLAG**, or **SKIP**. Nothing silently dropped.

VibeCoder integration is a thin, later phase (§11). The working `commons_new` runtime is NOT
ripped out.

**Design stance (important):** RemADK is a **fully standalone, batteries-included** framework.
VibeCoder is only an *idea source* — RemADK does NOT depend on it and does NOT mirror it
1:1. When a user imports `remadk` (+ optionally `remtools`), they get a **complete ecosystem
out of the box** — loop, Master/sub-agents, memory, skills, MCP, A2A, streaming, observability,
checkpoint, credentials — all prebuilt. The user only adds their own prompts, tools, and config.
They never rebuild plumbing. Everything is built from RemADK going forward; RemADK is the base
for every agent/sub-agent/system in the product.

**Additional locked decisions (this round):**
8. **A2A is CORE**, always present in `remadk/a2a/` (not an external/optional concern). Serving a
   card is opt-in per Master, but the capability ships in-package.
9. **Config-first.** A **Pydantic configuration** system is the primary way to configure
   everything (credentials, features, memory, loop/chain behavior, storage, observability).
   Three interchangeable sources with precedence: explicit Pydantic config object > config file
   (`remadk.toml`/`.yaml`) > environment (`REM_AI_*`). The user is never forced to juggle many
   env vars — one typed config covers it.
10. **Package manager: `uv` only** (core requirement) for both packages.
11. **Total observability.** Every pass AND every failure is traced with full context (OTel),
    granular per component — never a single lump dump. Plus **usage metrics** to categorize which
    parts of RemADK are hot/cold. If anything breaks anywhere, it is fully retraceable.
12. **Configurable control flow.** An agent may run as an autonomous loop OR a user-defined
    chain / sub-agent workflow. Loop-call count, step budgets, chain wiring — all configurable
    via the Pydantic config (or at construction, or via env).

---

## 1. What is in / out (decision summary)

**WILL BUILD — RemADK core:** single-root Master + sub-agents (hardened, token-lean); 3-layer
memory (short=compaction, long=facts KV, episodic=vector task records); learning loop
(retrieve-before-execute); auto-skill generation (agentskills.io schema); lazy skill loading;
MCP; event streaming; OTel observability (fail-open); durable checkpoint/resume; history
compaction; prompt caching; cron scheduling; agent activity records + state continuity;
batch/parallel runs with checkpointing; generic `REM_AI_*` credential layer + auto model
listing + OpenRouter; vision-analysis + image-generation gated by config flags; reflection /
self-heal node.

**WILL BUILD — RemTools (optional, opt-in per agent):** Playwright browser automation
(controlled env); SSH remote exec (predefined, off by default); folder-bound sandbox code
execution (robust, no failures); Docker-hardened runner; file diff/move tools.

**SKIP (explained, not built):** anti-detection browser; messaging channels (Telegram/Slack/
Discord/WhatsApp/Signal/Matrix); systemd / curl-install / auto-update; AWS Bedrock; NVIDIA NIM;
Nous Portal OAuth; credential rotation/failover; RL trajectory training; Atropos RL; ShareGPT
export; trajectory compression; 11 tool-call parsers (LangChain `bind_tools` already normalizes
tool calls across providers — solved for free).

**ALREADY GOOD (keep as designed):** RPC zero-context task chaining → already our scoped-context
+ artifact-by-path delegation (§4a); Ollama/vLLM/TGI → auto-handled via openai-compatible engine.

---

## 2. Reference: current code → RemADK/RemTools module

| Current VibeCoder code | New module | Package |
|---|---|---|
| `commons_new/model.py` (`LangChainModel.next_turn`) | `models/factory.py` + LangGraph node | RemADK |
| `commons_new/agent.py` + `master.py` (loop) | `agent/loop.py` + `agent/base.py` + `agent/master.py` | RemADK |
| `commons_new/tools/base.py` (`Tool/ToolContext/ToolResult/ToolRegistry`) | `tools/base.py` + `tools/registry.py` | RemADK |
| `configuration/services/credentials.py` (`resolve_ai_execution`, `DEFAULT_TIER_MODELS`) | `models/resolver.py` | RemADK |
| `commons/call_llm.py` (provider switch) | `models/factory.py` | RemADK |
| `commons/llm_discovery.py` (`LLMDiscoverer`) | `models/discovery.py` | RemADK |
| `commons/llm_structured.py` (`cacheable_system`) | `models/caching.py` | RemADK |
| `mcp_servers/services/mcp_client.py` + `tool_adapter.py` | `mcp/client.py` | RemADK |
| `commons/services/event_bus.py` (3-layer, seq, replay) | `streaming/events.py` | RemADK |
| `commons/services/perf_logger.py` (spans, attribution) | `observability/otel.py` | RemADK |
| `commons_new/skills/base.py` (markdown playbooks) | `skills/registry.py` | RemADK |
| `commons/services/file_ingestion.py` + `commons_new/attachments.py` | `attachments/ingestion.py` | RemADK |
| central mem0/Qdrant memory (concept) | `memory/` (3-layer) | RemADK |
| *(absent today)* durable resume | `persistence/checkpoint.py` | RemADK |
| *(absent today)* history compaction | `compaction/history.py` | RemADK |
| *(absent today)* episodic memory + learning loop | `memory/episodic.py` + `memory/learning.py` | RemADK |
| *(absent today)* auto-skill generation | `skills/autogen.py` | RemADK |
| *(absent today)* cron scheduling | `schedule/cron.py` | RemADK |
| *(absent today)* eval | `eval/harness.py` | RemADK |
| `commons_new/tools/fs_tools.py` (run_command, fs) | `remtools/codeexec/`, `remtools/files/` | RemTools |

---

## 3. Package layout

```
remadk/                              # CORE package
├── pyproject.toml                   # deps §9; NO Django, NO Redis hard dep
├── README.md  ·  .env.example       # REM_AI_* canonical template
└── remadk/
    ├── __init__.py                  # public API §8
    ├── config/                      # Pydantic config system (file + env + object)
    │   ├── models.py · loader.py · sources.py
    ├── metrics/                     # usage analytics (hot/cold component telemetry)
    │   ├── usage.py · registry.py
    ├── workflow/                    # user-defined chains / sub-agent workflows
    │   ├── chain.py · graph.py
    ├── models/                      # credential + LLM client layer
    │   ├── resolver.py · factory.py · discovery.py · caching.py · openrouter.py
    ├── agent/                       # the runtime
    │   ├── base.py · master.py · subagent.py · delegation.py
    │   ├── loop.py · reflection.py · supervisor.py
    ├── a2a/                         # agent-to-agent (open protocol)
    │   ├── card.py · server.py · client.py · tasks.py · artifacts.py
    ├── storage/                     # pluggable persistence layer
    │   ├── base.py · local.py · postgres.py · vector.py · redis.py
    ├── memory/                      # 3-layer memory + learning
    │   ├── base.py · short_term.py · long_term.py · episodic.py · learning.py · providers.py
    ├── skills/                      # skills + auto-generation
    │   ├── registry.py · autogen.py · agentskills.py   # agentskills.io schema import/export
    ├── tools/                       # core tool layer (generic only)
    │   ├── base.py · registry.py · builtin/            # finish/ask/status/web_search/read_attachment
    ├── mcp/                         # mcp/client.py
    ├── streaming/                   # events.py (seq, replay, pluggable sink)
    ├── observability/               # otel.py (fail-open, nested spans)
    ├── persistence/                 # checkpoint.py (Postgres/Sqlite/InMemory)
    ├── compaction/                  # history.py
    ├── schedule/                    # cron.py (recurring agent jobs)
    ├── activity/                    # records.py (agent activity log + state continuity)
    ├── daemon/                      # background.py (default OFF; auto-skill-gen post-run)
    ├── attachments/                 # ingestion.py + vision.py + imagegen.py (config-gated)
    ├── eval/                        # harness.py
    └── runner.py                    # run_master(...) + batch/parallel runner

remtools/                            # OPTIONAL tools package
├── pyproject.toml                   # depends on remadk; extras per tool (playwright, paramiko, docker)
├── README.md
└── remtools/
    ├── __init__.py                  # register_remtools(agent, allow=[...]) opt-in helper
    ├── browser/                     # Playwright controlled automation
    ├── ssh/                         # SSH remote exec (off by default)
    ├── codeexec/                    # folder-bound sandbox code execution
    ├── docker_runner/              # Docker-hardened exec runner
    └── files/                       # file diff / move tools
```

---

## 4. RemADK core — how the pieces work

### 4a. Master-always + sub-agents (token-lean, hardened)
- **`agent/master.py`** — the ONE root. Owns global state, memory, plan, HITL/ask gate,
  `SubAgentRegistry`, root checkpoint thread, root OTel span. Tools = delegation-only
  (`plan/delegate/ask_user/finish/remember/use_skill`). Self-classifies each input
  (chat/clarify/plan/delegate) in one cheap loop (mirrors `MasterAgent.run`).
- **`agent/base.py`** — `Agent`, the sub-agent building block. May own its own `sub_agents`
  (hierarchical), but cannot be a root. Constructing it does not start a runtime.
- **`agent/subagent.py`** — `SubAgentRegistry` + `as_tool(agent)` → `delegate_to_<name>(task)`.
  Sub-agent runs its own graph with its own tools, own child checkpoint thread, own nested span.
- **`agent/delegation.py`** — `DelegateTool`: builds the sub-agent's **scoped context** (task
  spec + compressed global summary, never master's full history → RPC zero-context-cost
  chaining), captures result; big artifacts returned by sandbox path, not inlined.
- **Token discipline (hard requirement):** scoped context · artifact-by-path · lazy skill load ·
  tiered model (cheap for master delegation, strong for leaf) · compaction on long runs · step
  budget + no-progress guard · checkpoint so failed sub-agents resume not restart.
- **Loop is configurable per agent + per sub-agent:** `mode="loop"` (default, agentic cycle) ·
  `mode="single_shot"` (one model turn → run tools once → END, no loop-back) · `max_steps=N`
  (loop, hard-capped). Single-shot drops the `tools→agent` edge (recursion_limit=1) → zero loop
  risk; use for classifier/formatter/extractor sub-agents. Master and each sub-agent set this
  independently.
- **`agent/supervisor.py`** — `langgraph-supervisor` for parallel fan-out of independent tasks
  (the 20-screen-app shape).
- **`agent/reflection.py`** — optional verify/self-heal node + conditional edge (emergent
  recovery as a graph cycle). Off by default, per-agent flag.

### 4b. 3-layer memory + learning loop
- **`memory/short_term.py`** — active context window management (delegates to `compaction`).
- **`memory/long_term.py`** — persistent key-value facts/preferences across sessions.
- **`memory/episodic.py`** — timestamped task records (goal, steps, tools used, success/fail)
  in a vector store; semantic-similarity retrieval. Bounded with a pruning policy (Hermes's
  store grows unbounded — we cap/prune).
- **`memory/learning.py`** — the loop: **before** a run, retrieve similar episodes → inject as
  guidance ("approach Y failed, Z worked"); **after** a run, write the new episode. Drives
  measurable improvement on repeated task types without retraining.
- **`memory/providers.py`** — pluggable `MemoryProvider` (in-memory default; vector adapters
  e.g. Chroma/Qdrant as extras). No hard external dep in core.

### 4c. Skills + auto-generation (agentskills.io)
- **`skills/registry.py`** — markdown playbook loader + `catalog()` + lazy `use_skill` tool.
- **`skills/agentskills.py`** — **agentskills.io standard** schema: import any external/community
  skill and export ours in the same format → portable, server-shareable.
- **`skills/autogen.py`** — after a successful complex task, distill a reusable skill (name/
  when_to_use/body) and persist to the library → lazy-loaded later. Runs inline or via the
  background daemon (4h).

### 4d. Credentials + models (generic, `REM_AI_*`)
- **`models/resolver.py`** — `ResolvedModel` + `CredentialResolver` Protocol + `EnvResolver`
  reading `REM_AI_*` (provider/api_key/base_url/engine, single `REM_AI_MODEL` or tiered
  `REM_AI_MODEL_HIGH/MID/LOW`, `REM_AI_DEFAULT_LEVEL`). Tier fallback + `DEFAULT_TIER_MODELS`
  ported. Engine deduced (base_url/custom → openai_compatible; vllm → vllm; else direct →
  Ollama/vLLM/TGI auto-handled). Pluggable hook so VibeCoder injects `resolve_ai_execution`.
- **`models/factory.py`** — provider switch (anthropic/openai/google/groq/openai-compatible);
  base_url + api_key into the client; streaming default; name normalization.
- **`models/openrouter.py`** — OpenRouter preset (200+ models via one key + base_url; uses the
  OpenAI-compatible path). Single env switch.
- **`models/discovery.py`** — `list_models()` auto-listing (known catalog or `/models` probe).
- **`models/caching.py`** — `cacheable_system()` prompt caching (Anthropic `cache_control`).

### 4e. Vision + image (config-gated)
- **`attachments/vision.py`** — vision analysis path; only active when the agent's central
  config flag `vision_supported=true` (from env/registry). If model not vision-capable, the
  capability is reported off, not silently failing.
- **`attachments/imagegen.py`** — image generation/processing, same config-gated pattern.
- **`attachments/ingestion.py`** — no-Django port of `FileIngestionService` (bytes→text→chunks→
  summary).

### 4i. Config-first (Pydantic) — one typed config, three sources
- **`config/models.py`** — typed `RemADKConfig` (Pydantic v2 / pydantic-settings) with nested
  models: `CredentialsConfig` (provider/api_key/base_url/model tiers/level), `MemoryConfig`,
  `StorageConfig`, `ObservabilityConfig`, `LoopConfig` (mode, max_steps, loop-call cap),
  `FeatureFlags` (vision_supported, image_gen, allow_background, a2a), `AgentConfig`/`MasterConfig`.
- **`config/sources.py` + `loader.py`** — resolve config from three interchangeable sources with
  precedence: **explicit Pydantic object > config file (`remadk.toml` / `remadk.yaml`) > env
  (`REM_AI_*`, `REM_OTEL_*`, …)**. One `load_config()` produces a validated `RemADKConfig`; every
  subsystem reads from it (no scattered `os.environ` lookups). The user can configure the entire
  framework from a single typed file — never forced to manage many env vars.
- Credentials + features + loop/chain behavior + storage + observability are ALL set this way.
  `Master.from_config(cfg)` / `Agent.from_config(cfg)` constructors, plus direct kwargs that
  override the file/env.

### 4j. Total observability + usage metrics (retrace anything)
- **Tracing (`observability/otel.py`):** every node, tool, MCP call, A2A task, LLM round-trip,
  memory op, and delegation gets its own OTel span with inputs/outputs/token attribution.
  **Every pass AND every failure** is captured — on failure, the span records the exception, the
  full args, the message/state context, and the parent chain, so any break is fully retraceable
  end-to-end (not a single lump log). Fail-open: exporter down never breaks a run. Granular,
  per-component, correlated by run_id + thread_id + span tree.
- **Usage metrics (`metrics/usage.py` + `registry.py`):** a separate analytics layer counting
  which modules / tools / skills / sub-agents / providers are invoked, how often, success/fail
  rates, latency, and cost — so the team can categorize **hot vs cold** parts of RemADK (what to
  optimize, what is unused). Emitted as OTel metrics + a queryable local rollup. Distinct from
  the trace spans (traces = "what happened in this run"; metrics = "what is used across runs").

### 4k. Configurable control flow — loop OR user-defined chain/workflow
- **`workflow/chain.py` + `graph.py`** — when an agent should NOT run as an open loop, the user
  defines an explicit **chain** (ordered steps) or **sub-agent workflow** (a small DAG of agents)
  and RemADK executes it deterministically. Mixable with looping agents inside the same Master.
- All of it is configurable: `mode` (`loop` / `single_shot` / `chain`), `max_steps`,
  loop-call cap, and the chain/workflow wiring — set per agent + per sub-agent via the Pydantic
  config, at construction, or via env. Default = autonomous loop; opt into chains when determinism
  is wanted.

### 4g. A2A — agent-to-agent (networked sub-agents)
- **`a2a/card.py`** — Agent Card generator at `/.well-known/agent.json`: name, description,
  `AgentSkill[]`, `AgentCapabilities`, security schemes (ports VibeCoder `a2a/discovery.py` +
  `a2a/skills.py`). Frameworks-agnostic, Linux-Foundation A2A.
- **`a2a/server.py`** — expose a `Master` as an A2A server: accept Tasks, run, stream, return
  Artifacts. Lets external agents (any framework) call ours.
- **`a2a/client.py`** — consume an external A2A agent as a **sub-agent**: discover its card →
  register in `SubAgentRegistry` → delegate via the SAME `delegate_to_<name>` path. A sub-agent
  is therefore in-process OR a remote A2A peer, transparently.
- **`a2a/tasks.py`** — Task lifecycle (submitted/working/input-required/completed/failed), async.
- **`a2a/artifacts.py`** — Artifact outputs (returned by path/ref, not inlined → token-lean).
- **Optional** per Master: `Master(..., a2a=True)` to publish a card + serve; off by default.

### 4h. Pluggable storage (no forced database)
- **`storage/base.py`** — `StorageProvider` protocol unifying ALL persistence: checkpointer,
  episodic vector store, long-term KV, activity records, event-replay buffer, skill library.
- **`storage/local.py`** — DEFAULT: SQLite + in-memory + filesystem → zero external services to
  start. **`storage/postgres.py`**, **`storage/vector.py`** (Chroma/Qdrant), **`storage/redis.py`**
  — opt-in extras, each swappable independently.
- Config-driven: `Master(storage="local"|"postgres"|custom_provider)`. Memory/checkpoint/activity
  backends can be mixed (e.g. Postgres checkpoint + Qdrant episodic). No hard DB dependency
  anywhere — everything degrades to local.

### 4f. Reliability + ops
- **`persistence/checkpoint.py`** — `make_checkpointer()` → Postgres/Sqlite/InMemory; durable
  resume by `thread_id`, incl. child sub-agent threads.
- **`compaction/history.py`** — summarize old turns past a token threshold.
- **`streaming/events.py`** — seq-numbered events, transient/durable, `replay(since_seq)`,
  pluggable `EventSink` (in-memory default; Redis/Channels optional, not a hard dep).
- **`observability/otel.py`** — OTel spans on every node/tool/MCP/LLM call with token
  attribution; **fail-open** (exporter down never breaks a run); OTLP via `REM_OTEL_*`.
- **`schedule/cron.py`** — recurring agent jobs (cron expr → run a Master on schedule).
- **`activity/records.py`** — durable record of every agent run/interaction + state continuity
  across reconnects (this is the user's "keep all activity records" — NOT messaging channels).
- **`daemon/background.py`** — background runtime, **default OFF**; when `allow_background=true`,
  runs post-work jobs (mainly auto-skill-gen). Honors checkpoint/durable resume.
- **`runner.py`** — `run_master(master, input, thread_id)` single entrypoint + a **batch/parallel
  runner** (run many tasks concurrently with checkpointing — reliable bulk execution; this is
  the reusable half of "trajectory generation" infra, with NO RL/training attached).
- **`eval/harness.py`** — `EvalCase` + `run_eval()` (trajectory-match + response checks).

---

## 5. RemADK core — MODULE TABLE

| Module (specific name) | Path | Purpose | What it does |
|---|---|---|---|
| **Master** | `agent/master.py` | single root orchestrator | owns global state/memory/plan/ask-gate; delegates only; never does leaf work |
| **Agent** | `agent/base.py` | sub-agent building block | config-driven worker; own tools/context; may nest sub-agents; not a root |
| **SubAgentRegistry** | `agent/subagent.py` | sub-agent catalog + agent-as-tool | registers sub-agents; wraps each as `delegate_to_<name>` |
| **DelegateTool** | `agent/delegation.py` | scoped delegation | builds scoped context, runs sub-agent, returns artifact-by-path (RPC zero-context-cost) |
| **GraphLoop** | `agent/loop.py` | the observe→act cycle | StateGraph: agent node + ToolNode + cond/loopback; budgets + no-progress guard |
| **Reflection** | `agent/reflection.py` | self-heal | optional verify node + failure→fix edge |
| **Supervisor** | `agent/supervisor.py` | parallel fan-out | independent sub-tasks run concurrently via langgraph-supervisor |
| **ShortTermMemory** | `memory/short_term.py` | working context | window management, overflow control |
| **LongTermMemory** | `memory/long_term.py` | facts/preferences | persistent KV across sessions |
| **EpisodicMemory** | `memory/episodic.py` | task-record vector store | timestamped goal/steps/outcome; semantic retrieval; bounded+pruned |
| **LearningLoop** | `memory/learning.py` | self-improvement | retrieve-before-execute + write-after; injects past episodes |
| **MemoryProvider** | `memory/providers.py` | pluggable backend | in-memory default; Chroma/Qdrant adapters as extras |
| **SkillRegistry** | `skills/registry.py` | playbook library | load markdown skills, catalog, lazy `use_skill` |
| **AgentSkillsIO** | `skills/agentskills.py` | standard compat | import/export agentskills.io-format skills |
| **SkillAutogen** | `skills/autogen.py` | auto-skill generation | distill reusable skill after successful task |
| **CredentialResolver** | `models/resolver.py` | LLM credential layer | `REM_AI_*` env → ResolvedModel; tiers; pluggable hook |
| **ModelFactory** | `models/factory.py` | build chat client | provider switch + base_url/api_key + streaming |
| **OpenRouter** | `models/openrouter.py` | 200+ models | OpenRouter preset over openai-compatible path |
| **ModelDiscovery** | `models/discovery.py` | auto model listing | catalog or `/models` probe |
| **PromptCaching** | `models/caching.py` | cost cut | `cache_control` on stable prefix |
| **VisionAnalysis** | `attachments/vision.py` | multimodal in | config-gated `vision_supported`; analyze images |
| **ImageGen** | `attachments/imagegen.py` | image out | config-gated image generation/processing |
| **AttachmentIngestion** | `attachments/ingestion.py` | file → context | bytes→text→chunks→summary |
| **MCPClient** | `mcp/client.py` | external tools | connect MCP servers → tools |
| **A2ACard** | `a2a/card.py` | agent card | publish `/.well-known/agent.json` (skills/capabilities/security) |
| **A2AServer** | `a2a/server.py` | expose Master | serve Tasks → run → return Artifacts to external agents |
| **A2AClient** | `a2a/client.py` | networked sub-agent | discover remote agent card → register as a sub-agent via same delegate path |
| **A2ATasks** | `a2a/tasks.py` | task lifecycle | submitted/working/input-required/completed/failed (async) |
| **A2AArtifacts** | `a2a/artifacts.py` | outputs | artifact refs returned by path (token-lean) |
| **StorageProvider** | `storage/base.py` | pluggable persistence | one protocol for checkpoint/episodic/KV/activity/events/skills |
| **LocalStorage** | `storage/local.py` | default backend | SQLite + in-memory + filesystem; zero external services |
| **PostgresStorage / VectorStorage / RedisStorage** | `storage/{postgres,vector,redis}.py` | opt-in backends | swap any backend independently; mixable |
| **EventStream** | `streaming/events.py` | live progress | seq events, replay, pluggable sink |
| **Observability** | `observability/otel.py` | tracing | OTel spans, token attribution, fail-open |
| **Checkpointer** | `persistence/checkpoint.py` | durable resume | Postgres/Sqlite/InMemory by thread_id |
| **Compaction** | `compaction/history.py` | token control | summarize old turns past threshold |
| **CronScheduler** | `schedule/cron.py` | recurring jobs | run a Master on a cron schedule |
| **ActivityRecords** | `activity/records.py` | audit + continuity | record all runs/interactions; state across reconnects |
| **BackgroundDaemon** | `daemon/background.py` | post-work jobs | default OFF; auto-skill-gen when enabled |
| **Runner** | `runner.py` | entrypoint + batch | `run_master(...)` + parallel/checkpointed bulk runs |
| **EvalHarness** | `eval/harness.py` | testing | trajectory + response metrics |
| **RemADKConfig** | `config/models.py` | typed config | Pydantic models for creds/memory/storage/loop/features |
| **ConfigLoader** | `config/loader.py` + `sources.py` | config resolution | object > file (`remadk.toml/.yaml`) > env precedence → one validated config |
| **UsageMetrics** | `metrics/usage.py` + `registry.py` | hot/cold analytics | count module/tool/skill/sub-agent usage, success/latency/cost |
| **WorkflowChain** | `workflow/chain.py` + `graph.py` | deterministic flow | user-defined chains / sub-agent DAGs as alternative to looping |

---

## 6. RemTools (optional) — TOOLKIT TABLE

All opt-in: `from remtools import register_remtools; register_remtools(agent, allow=["codeexec", ...])`.
Each agent only gets the toolkits explicitly allowed. None wired by default.

| Toolkit (specific name) | Path | Tool name(s) exposed | Purpose | What it does | Default |
|---|---|---|---|---|---|
| **SandboxCodeExec** | `remtools/codeexec/` | `run_code`, `run_shell` | folder-bound code/shell execution | runs code strictly inside the agent's sandbox dir; no escape; captures stdout/err; robust, no-fail contract | opt-in |
| **DockerRunner** | `remtools/docker_runner/` | `run_in_container` | hardened isolated execution | if Docker present, runs code in a hardened container (read-only root, dropped caps, PID/CPU/mem limits) bound to workdir; else falls back to SandboxCodeExec | opt-in |
| **BrowserAutomation** | `remtools/browser/` | `browse`, `click`, `type`, `screenshot`, `extract` | controlled web automation | Playwright-driven navigate/click/type/screenshot/scrape in a controlled (non-stealth) browser | opt-in, least-priority (may be skipped) |
| **SSHRemote** | `remtools/ssh/` | `ssh_run`, `ssh_copy` | remote server exec | predefined paramiko-based remote command/file ops; only active if the agent explicitly allows it | opt-in, OFF by default |
| **FileDiffMove** | `remtools/files/` | `diff_files`, `move_file`, `apply_diff` | richer file edits | Hermes-style read/write/move/diff helpers (inline diff apply) | opt-in |

**Explicitly NOT in RemTools:** anti-detection/stealth browser; CAPTCHA/2FA bypass.

---

## 7. Concepts (recorded for the doc; not built)

- **Docker hardening** — locked container (ro-root, cap-drop, PID/CPU/mem caps) to contain
  untrusted code. → realized as `remtools/docker_runner/`, optional.
- **Modal / Singularity / HPC** — remote/cloud/cluster compute backends for heavy GPU/parallel
  work. Niche, research-scale → **SKIP**.
- **Credential rotation/failover** — multiple keys per provider, rotate/failover on rate-limit/
  revoke. → **SKIP** (single key per provider for now; trivial later).
- **RL trajectory generation / Atropos / ShareGPT / trajectory compression** — record agent runs
  as (state→tools→outcome) data, score, and train/fine-tune models (Atropos = Nous RL framework;
  ShareGPT = dataset format; compression = shrink the store). Model-training only → **SKIP**. The
  reusable half (batch + parallel + checkpoint for reliable bulk *running*) IS built in `runner.py`.
- **11 tool-call parsers** — per-model tool-call syntaxes. LangChain `bind_tools` already
  normalizes these across providers → **SKIP** (solved for free).
- **RPC zero-context-cost chaining** — already our scoped-context + artifact-by-path delegation.

---

## 8. Public API

```python
# RemADK core
from remadk import Master, Agent, Supervisor, tool, ToolContext, ToolResult
from remadk import run_master, run_batch
from remadk.models import EnvResolver, ResolvedModel, list_models
from remadk.memory import EpisodicMemory, LearningLoop
from remadk.skills import SkillRegistry, import_agentskill
from remadk.mcp import connect_mcp

# RemTools (optional, separate install)
from remtools import register_remtools     # opt-in per agent

from remadk.config import load_config, RemADKConfig

# Option A — config-first (one typed file: remadk.toml / .yaml, or env, or object)
cfg = load_config()                       # object > file > env precedence
master = Master.from_config(cfg)

# Option B — direct construction (kwargs override file/env)
researcher = Agent("researcher", tools=[web_search], mode="single_shot")
builder    = Agent("builder", reflection=True, mode="loop", max_steps=40)
register_remtools(builder, allow=["codeexec", "files"])   # opt-in only
master = Master("orchestrator", sub_agents=[researcher, builder],
                memory="episodic", vision_supported=True, allow_background=False, a2a=True)

async for ev in run_master(master, user_input, thread_id="sess-123"):
    ...
```
Single-root invariant enforced: `run_master` requires a `Master`; an `Agent` cannot be a root.
Checkpoint, OTel (traces + usage metrics), caching, compaction, learning loop, A2A capability =
present by default. Background daemon + A2A serving = OFF unless enabled. Everything configurable
via the Pydantic config, at construction, or via env.

---

## 9. Dependencies

- **RemADK core:** `langgraph`, `langchain-core`, `langgraph-checkpoint-postgres`,
  `langgraph-checkpoint-sqlite`, `langgraph-supervisor`, `langchain-mcp-adapters`,
  `opentelemetry-sdk`, `opentelemetry-exporter-otlp`; provider extras `langchain-anthropic`,
  `langchain-openai` (covers OpenRouter/Ollama/vLLM/TGI), `langchain-google-genai`,
  `langchain-groq`; memory extras `chromadb`/`qdrant-client`; attachments extras `pypdf`,
  `openpyxl`, `python-docx`; config `pydantic`/`pydantic-settings` (CORE); A2A `a2a-sdk` or a
  lightweight in-house A2A server/client over Starlette/httpx (CORE module, transport dep light);
  storage extras `psycopg`/`qdrant-client`/`redis` (OPTIONAL). Python 3.13, **`uv`-managed (core
  requirement)**. NO Django, NO Redis hard dep — all storage backends optional, A2A in-package.
- **RemTools:** depends on `remadk`; per-tool extras — `playwright` (browser), `paramiko` (ssh),
  `docker` (docker_runner). Each toolkit installable independently.

---

## 10. Build sequencing

1. **Scaffold** both packages (`uv`-managed) + `pyproject.toml` + **Pydantic config system**
   (`config/` models + loader, object>file>env precedence) + `remadk.toml` + `.env.example`.
   The config + observability spine come FIRST so every later module wires into them.
2. **Credential layer** (`models/`): resolver → factory → openrouter → discovery → caching. Unit
   tests env-only + fake client.
3. **Tools core** (`tools/`): base, registry, builtin, LangChain adapter.
4. **Agent loop** (`agent/loop.py` + `base.py`) on LangGraph + InMemorySaver; fake-model proof.
5. **Master + sub-agents** (`master.py/subagent.py/delegation.py`): single-root invariant, scoped
   delegation, token discipline, child threads/spans. 1-master/2-subagent proof.
6. **Memory** (`memory/`): short/long/episodic + learning loop; retrieve-before/write-after proof.
7. **Skills** (`skills/`): registry + agentskills.io import/export + autogen.
8. **Persistence + compaction** + durable-resume test (kill mid-run, resume; incl. child thread).
9. **Streaming + OTel** (fail-open, nested trace tree, pass+failure capture, retrace) +
   **usage metrics** (hot/cold analytics) + **activity records**.
10. **Cron scheduler** + **background daemon** (default OFF) + **batch/parallel runner**.
11. **Vision/image** config-gated paths + **attachments**.
12. **Pluggable storage** (`storage/`): protocol + local default; prove episodic/checkpoint/KV
    on local, then swap one backend to Postgres/Qdrant with no code change.
13. **A2A** (`a2a/`): card + server (expose Master) + client (remote sub-agent) + task lifecycle.
14. **RemTools**: codeexec (folder-bound, robust) → docker_runner → files → browser → ssh.
15. **Eval harness** + `examples/` (Master + 2 sub-agents, A2A peer demo, RemTools opt-in) + READMEs.

---

## 11. VibeCoder integration (LATER, thin — not in this build)

`backend/apps/commons_new/remadk_bridge.py`: a `CredentialResolver` wrapping
`resolve_ai_execution` → `ResolvedModel`, and an `EventSink` forwarding RemADK events to the
existing `CentralEventBus`. New fleet agents become RemADK-based while reusing the encrypted
`GroupCredential` store + existing WS transport. The working code-builder (`commons_new`) is
untouched.

---

## 12. Verification

- **Unit:** `cd remadk && uv run pytest` — resolver tier-fallback, factory/OpenRouter switch,
  loop terminals (fake model), no-progress guard, compaction threshold, event seq/replay,
  episodic write/retrieve, learning-loop injection, skill autogen + agentskills import.
- **Master/sub-agents:** assert correct delegation, sub-agent runs with ONLY its tools + scoped
  context (no master-history bleed), results fold back, OTel sub-spans nested under master,
  `Agent` alone rejects `run_master`, killed sub-agent resumes from child thread_id, token
  budget honored.
- **Durable resume:** kill mid-graph, re-invoke same thread_id, continue (Sqlite + Postgres).
- **OTel:** spans for each node/tool/MCP/LLM/A2A/memory op with token attribution; run still
  succeeds when exporter unreachable (fail-open). Force a failure mid-run → assert the span tree
  captures the exception + args + state context and the whole run is retraceable by run_id.
- **Config:** identical behavior from a Pydantic object, a `remadk.toml`, and env-only — assert
  precedence (object > file > env) and that no subsystem reads `os.environ` directly.
- **Usage metrics:** run a mixed workload → assert per-module/tool/sub-agent usage counts,
  success/latency/cost rollup, and hot/cold categorization are emitted.
- **Workflow/chain:** define an explicit chain + a sub-agent DAG → assert deterministic execution
  (no looping) and that `max_steps`/loop-call cap are honored when looping IS enabled.
- **Credentials e2e:** set only `REM_AI_BASE_URL` + `REM_AI_API_KEY`; `list_models` auto-lists;
  agent runs with no other config. OpenRouter preset reaches 200+ models with one key.
- **Learning:** run N similar tasks; assert episodic retrieval injected and false-starts drop.
- **Vision/image flags:** `vision_supported=false` → capability reported off (no crash);
  `=true` with vision model → image analyzed.
- **Cron/daemon:** scheduled Master fires on cron; daemon stays off unless `allow_background`;
  when on, auto-skill-gen produces a skill post-run.
- **Batch runner:** N tasks run in parallel with checkpointing; all complete; killed batch resumes.
- **Storage pluggability:** run the full episodic/checkpoint/KV/activity suite on `local`
  (SQLite + filesystem, no external service); then set `storage="postgres"` (+ Qdrant episodic)
  and re-run identical tests — assert pass with zero code change and mixable backends.
- **A2A:** publish a Master's Agent Card at `/.well-known/agent.json`; an external A2A client
  invokes a Task and receives an Artifact; conversely register a remote A2A agent as a sub-agent
  and assert the Master delegates to it via the same `delegate_to_<name>` path; task lifecycle
  transitions observed; artifacts returned by ref.
- **RemTools:** codeexec stays inside sandbox dir (escape attempts blocked, no failures);
  docker_runner falls back to codeexec when Docker absent; ssh OFF unless allowed; browser/files
  only present when `register_remtools(allow=[...])` includes them.

---

## 13. Open items / risks

- **Two top-level dirs** violate CLAUDE.md's no-top-level rule — accepted by explicit user choice
  for reusable framework packages. Add `remadk/.venv`, `remtools/.venv`, `*/dist/`, `*/*.egg-info`
  to root `.gitignore` + `.dockerignore`.
- **LangGraph version churn** — pin versions; isolate the surface in `agent/loop.py`.
- **Episodic store growth** — enforce a pruning/cap policy (Hermes's grows unbounded).
- **MCP transport quirks** — keep a fallback port of `MCPClientService`'s Accept-header/SSE
  handling if `langchain-mcp-adapters` misses edge cases.
- **RemTools safety** — codeexec/docker_runner must be containment-tested before exposure.
- **Docs:** design doc → `docs/2026-06-20-remadk-framework.md` (beyond each package README).
```