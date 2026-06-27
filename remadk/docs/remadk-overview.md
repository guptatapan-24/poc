# RemADK — Overall Working & Features

Date: 2026-06-22

A reference overview of **RemADK**, the agent framework that VibeCoder builds on,
and its sibling **RemTools** capability package. For the build-history and
per-step verification, see [`remadk-framework.md`](./remadk-framework.md).

---

## 1. What RemADK is

RemADK is a generic, batteries-included **agent framework built on LangGraph**
with **zero Django dependency**. It gives you a Master + sub-agents runtime with
scoped delegation, 3-layer memory, skills, durable persistence, streaming and
observability, scheduling, attachments/vision, pluggable storage, and A2A
interop — and the whole thing **runs offline** with a bundled fake chat model
(no API key or network needed to run the test suite or examples).

Heavy or abusable capabilities (code execution, Docker, files, browser, SSH)
live in the **separate, opt-in RemTools package** — nothing dangerous is wired
by default.

It lives in the repo as two standalone uv-managed packages (`remadk/`,
`remtools/`) and is consumed by `backend/apps/vibecoder_agent/` as a dependency.

---

## 1a. Architecture at a glance

```mermaid
flowchart TB
    caller["Caller (VibeCoder / CLI / cron)"]
    caller --> runner["runner.py<br/>run_master · run_master_result · run_batch<br/>(single-root invariant)"]

    runner --> master

    subgraph master["Master (root agent)"]
        direction TB
        loop["LangGraph StateGraph loop"]
        agentN["agent node<br/>model round-trip · bind_tools"]
        toolsN["tools node<br/>execute vs ToolContext"]
        loop --- agentN
        loop --- toolsN
        agentN -->|tool_calls| toolsN
        toolsN -->|loop back| agentN
        agentN -->|plain answer / finish| done(("END"))
    end

    toolsN -->|delegate_to_x| subs
    subgraph subs["Sub-agents (scoped, fresh ctx)"]
        direction LR
        s1["Agent: researcher"]
        s2["Agent: writer"]
        s3["RemoteAgent (A2A peer)"]
    end

    subgraph cross["Cross-cutting subsystems"]
        direction LR
        cfg["config<br/>object > file > env"]
        mem["memory<br/>short · long · episodic + learning"]
        skl["skills<br/>catalog + use_skill + autogen"]
        per["persistence<br/>checkpoint · compaction"]
        sto["storage<br/>one protocol, swappable"]
        obs["streaming · observability · metrics · activity"]
    end

    subgraph tools["RemTools (opt-in, sandboxed)"]
        direction LR
        ce["codeexec"]
        dk["docker_runner"]
        fl["files"]
        br["browser"]
        sh["ssh"]
    end

    master -.uses.-> cross
    subs -.uses.-> cross
    toolsN -.allow=[...].-> tools

    a2a["A2A server / ASGI<br/>/.well-known/agent.json"]
    master -.expose.-> a2a
    s3 -.JSON-RPC.-> a2a
```

The Master runs the loop; sub-agents are invoked via scoped delegation (each in
its own fresh `ToolContext`). Every subsystem (config, memory, skills,
persistence, storage, observability) is cross-cutting and pluggable. RemTools is
opt-in per agent, and any Master can be exposed as — or consume — an A2A peer.

---

## 2. Core concepts

| Concept | What it is |
|---------|-----------|
| **Agent** | A single LLM worker with a tool registry, running an observe→act loop. Cannot be a root. |
| **Master** | An Agent that orchestrates sub-agents. The **only** thing allowed to be a root run (single-root invariant). |
| **ToolContext** (`ctx`) | Per-run state object carried into tools — runtime dict, emit callback, finish/ask signals, delegation results. |
| **Tool** | A `@tool`-decorated callable; schema inferred and bound to the model via `bind_tools` (provider-neutral). |
| **Delegation** | `delegate_to_<name>` — the Master hands a scoped task to a sub-agent (local or remote A2A peer). |
| **Skill** | A named, on-demand knowledge/procedure body (SKILL.md shape); the model sees only the catalog, fetches the body via `use_skill`. |

---

## 3. How a run works

The agent loop is a LangGraph `StateGraph` with two nodes wired by conditional
edges (`remadk/agent/loop.py`):

```
START → agent ──(tool_calls?)──→ tools ──(loop back)──→ agent → … → END
              └─(plain answer)──────────────────────────────────→ END
```

- **`agent` node** — one model round-trip. Tools are bound via `bind_tools`
  (this normalises tool-call syntax across providers for free). Each turn opens
  an observability span, records a usage metric, and emits an `llm_turn` event.
- **`tools` node** — executes each requested tool against the run's `ToolContext`,
  appends `ToolMessage` results, and emits a `tool_result` per call.
- **Conditional edges** decide continue-vs-stop and **guarantee termination**:
  `finish` / `ask_user` signals, `max_steps` / `loop_call_cap` budgets, and a
  **no-progress guard** (a tool step where every call errored).

Two loop modes:
- **`loop`** (default) — full agentic cycle, hard-capped.
- **`single_shot`** — one model turn → one tool batch → END (no loop-back).
  Used for classifier/formatter/extractor sub-agents: zero loop risk.

**A key correctness detail:** LangGraph copies the per-invoke `config` (which
carries `ctx`) between nodes, so mutations to `ctx` don't cross the graph
boundary back to the caller. Loop-control signals (`finished`, `pending`,
`final_summary`) and delegation results are therefore **mirrored from the live
ctx into graph state** inside the `tools` node — conditional edges read those off
*state* because edges never receive `config`. The event `emit` callback is a
plain reference, so it survives the node copy and events from nested sub-agents
still reach the one shared stream.

### Entrypoints (`remadk/runner.py`)

- `run_master(master, input, …)` — async generator streaming granular
  seq-numbered events (`llm_turn` / `tool_result` / `delegation` / `status`),
  ending with a `result` event carrying `last_seq` so a reconnecting client
  resumes via `stream.replay(last_seq)`.
- `run_master_result(master, input, …)` — convenience: drains the stream and
  returns just the final result dict (`text`, `delegations`, `state`, …).
- `run_batch(master, inputs, max_concurrency=4, …)` — bounded-concurrency
  fan-out, each task on its own checkpointed thread.

The single-root invariant is enforced here: passing a bare `Agent` raises
`TypeError`.

---

## 4. Configuration

One typed `RemADKConfig` (Pydantic v2), resolved with precedence
**object > file (`remadk.toml`/`.yaml`) > env (`REM_AI_*`)**. No subsystem reads
`os.environ` directly — only `config/sources.py` does.

- Generic credentials: `REM_AI_API_KEY` + `REM_AI_BASE_URL` ride **one
  openai-compatible path**, so OpenRouter / Ollama / vLLM / TGI all work with one
  key. Engine is deduced (a custom base_url ⇒ openai-compatible).
- Optional **tier split**: `model_high` / `model_mid` / `model_low` (cheap vs
  strong) with high→mid→low fallback.
- `CredentialResolver` is a Protocol, so VibeCoder can inject its own
  `resolve_ai_execution` without pulling Django into RemADK.

---

## 5. Feature areas

### Agents & delegation (`agent/`)
Master single-root invariant; loop / single_shot modes. **Scoped delegation**
(RPC, zero-context-cost): `delegate_to_<name>` runs the sub-agent in its **own
fresh ToolContext** seeded with only the task spec (+ optional compressed
`global_summary`) — never the master's message history (verified: master history
never appears in the sub-agent's messages). Full results kept by ref in
`ctx.runtime['delegations']`; only a digest is inlined back.

### Memory & learning (`memory/`)
3-layer, all in-memory by default, pluggable:
- **Short-term** — context-window budget; compacts via hook else trims oldest
  non-system turns (≈4-chars/token estimate, no tokenizer dep).
- **Long-term** — persistent KV facts/preferences → `[KNOWN FACTS]` block.
- **Episodic** — timestamped task records in a vector store, cosine retrieval,
  hard size cap (oldest-evicted, never unbounded). Default `HashingEmbedder` is
  deterministic → retrieval works offline; swap any `Embedder` for real ones.
- **Learning loop** — *retrieve-before-execute* injects similar past episodes as
  `[LEARNED FROM PAST SIMILAR TASKS]` (failures flagged "avoid"); *write-after*
  records the new episode.

### Skills (`skills/`)
Registry + agentskills.io import/export + auto-generation. The model sees only
the **lean catalog** (name + one-line description); the full body is fetched on
demand via `use_skill` → prompt cost stays flat as the library grows. `load_dir`
imports `*.md` skills; `SkillAutogen` distils a reusable skill from a successful
complex run (gated by success + min_steps; fail-open).

### Persistence & compaction (`persistence/`, `compaction/`)
`make_checkpointer(backend)` factory: `memory` (default, sync+async), `sqlite`
(durable file, sync-only), `postgres` (extra). The checkpointer is **shared down
to delegated child threads**, so sub-agents checkpoint under the same saver.
Durable resume by `thread_id` verified across process restart. `HistoryCompactor`
folds old turns into one `[SUMMARY OF EARLIER CONVERSATION]` system message once
the window crosses `trigger_tokens` (model summariser or deterministic fallback).

### Streaming, observability & metrics (`streaming/`, `observability/`, `metrics/`, `activity/`)
- **EventStream** — monotonic `seq` events, durable (buffered for `replay`) vs
  transient, pluggable `EventSink`.
- **Observability** — always-on **in-process span tree**, fail-open; per span
  captures exception + args + state context, so passes *and* failures are fully
  retraceable. Optionally mirrored to OTLP (a broken exporter never breaks a run).
- **Usage metrics** — per module/tool/sub-agent/provider, hot/cold, accumulated
  across runs with token attribution.
- **ActivityLog** — one record per run (agent, goal, status, timing, steps,
  outcome) with `by_thread` continuity.

### Scheduling & background (`schedule/`, `daemon/`)
- **CronScheduler** — runs a Master on a standard 5-field cron expr via a
  zero-dep `CronExpr` (`*`, ranges, steps, lists; dow 0/7 = Sunday; dom∧dow union
  rule). Pure `matches()`/`due_jobs()` core + async `tick()` fires due jobs once
  per minute → provable offline without sleeping; `run_forever`/`stop` on top.
- **BackgroundDaemon** — **default OFF** (`submit` is a no-op until enabled).
  Zero-dep async work queue; common job is auto-skill-gen offloaded via
  `asyncio.to_thread`. **Fail-open per job** — one raising job never kills the
  worker.

### Attachments, vision & image (`attachments/`)
- **AttachmentIngestor** — bytes → extracted text → overlapping chunks +
  summary. Text/md/json/csv/code decode natively; PDF/DOCX use `pypdf`/
  `python-docx` only if installed and **fail soft** to a placeholder. The
  `read_attachment` tool exposes files by name / one chunk at a time so a large
  file never bloats the prompt.
- **VisionAnalyzer** / **ImageGenerator** — both **config-gated**
  (`features.vision_supported` / `features.image_gen`): off ⇒ clean
  "capability off" result, never a crash. Vision builds a provider-neutral
  multimodal message; image-gen takes a pluggable backend callable.

### Pluggable storage (`storage/`)
One `StorageProvider` protocol unifies **all** persistence (checkpointer,
episodic, long-term KV, activity, event sink, skills) — one factory method per
axis. `LocalStorage` is the zero-external-services default + reference impl.
`CompositeStorage` overrides individual axes so backends **mix** (e.g. Postgres
checkpoint + Qdrant episodic + local KV/skills) with no change to consumers.
`postgres`/`vector`/`redis` are opt-in single-axis overrides; each raises a
**clear, actionable ImportError** (e.g. `uv add 'remadk[vector]'`) when the extra
is missing.

### A2A interop (`a2a/`)
Agent-to-Agent in both directions, behind the **same** `delegate_to_<name>`
surface — the Master never knows a worker is remote.
- **Expose** a Master as a peer: `AgentCard` at `/.well-known/agent.json`,
  `A2AServer` dispatching JSON-RPC (`agent/card`, `message/send`, `tasks/get`,
  `tasks/cancel`), full task lifecycle (`submitted→working→completed|failed|
  canceled`) with `Artifact` by-ref delivery, and a framework-free ASGI app.
- **Consume** a peer: `RemoteAgent` is a remote peer dressed as an `Agent` —
  register it in `Master(sub_agents=[…])` and delegation Just Works.
- Transports: `InProcessTransport` (offline-provable) and opt-in `HTTPTransport`
  (JSON-RPC over httpx).

### Eval (`eval/`)
Dependency-free scorer: declare `EvalCase`s (input + `expect_substrings` /
`expect_delegations` / custom predicate), give `run_eval` a per-case Master
factory, get an `EvalReport` (pass/fail, reasons, latency, `render()` table).
A crashing/failing case is recorded, never aborts the suite.

---

## 6. RemTools — opt-in capabilities (`remtools/`)

**Nothing is wired by default.** Each agent gets only what it allows:
`register_remtools(agent, allow=["codeexec", "files"], sandbox=…)`. Unknown
toolkit ⇒ `ValueError`; a heavy toolkit with a missing extra ⇒ clear ImportError.

Toolkits, escalating in power:

| Toolkit | What it does | Notes |
|---------|--------------|-------|
| `_sandbox` | Safety core | `SandboxFS` rejects every path escape (`..`/absolute outside root); `SandboxCodeExec` runs python `-I`/shell under a **no-fail contract** (errors → structured result, never raised). |
| `codeexec` | `run_code` / `run_shell` | Folder-bound; the default exec path. |
| `docker_runner` | `run_in_container` | Hardened throwaway container (`--network none --read-only --cap-drop ALL`, tmpfs, limits); **falls back** to codeexec if Docker absent. |
| `files` | `read_file` / `write_file` / `list_dir` | All through `SandboxFS`; escape → error observation. |
| `browser` | `browse` | Playwright headless body-text. Needs `remtools[browser]`. |
| `ssh` | `ssh_run` | paramiko. Most sensitive; off unless explicitly allowed. |

---

## 7. How VibeCoder uses it

`backend/apps/vibecoder_agent/` builds the front-door + builder agents on RemADK
as a dependency, behind a feature flag (`VIBECODER_AGENT_REMADK`). A bridge wraps
VibeCoder's existing `commons` tools as RemADK tools, and the planned thin
integration injects `resolve_ai_execution` as the `CredentialResolver` and an
`EventSink` onto the existing event bus — so fleet agents become RemADK-based
while reusing the encrypted credential store and WS transport, with **no Django
pulled into RemADK**.

---

## 8. Running it

```bash
cd remadk
uv sync                      # core (offline-capable)
uv sync --extra openai       # + a provider client
uv run pytest                # offline; no key/network — 107 passed, 2 skipped
uv run python examples/master_with_subagents.py   # Master + 2 sub-agents
```

Optional extras: `postgres`, `vector`, `redis`, `chroma`, `otlp`, `attachments`,
`mcp`, `supervisor`, `a2a`.
