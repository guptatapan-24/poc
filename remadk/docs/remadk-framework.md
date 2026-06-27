# RemADK + RemTools — Foundation Slice (Steps 1–15)

Date: 2026-06-20
Branch: `worktree-remadk-foundation`
Plan of record: [`docs/PLAN_REMADK_REMTOOLS.md`](./PLAN_REMADK_REMTOOLS.md)

## What this slice delivers

The first vertical slice of the RemADK framework — a runnable agent runtime on
LangGraph with **zero Django dependency**, plus the opt-in surface of the sibling
RemTools package. Implements **all** plan build-sequence steps **1–15**:

1. **Scaffold + config + observability spine** (`remadk/`, `remtools/`)
2. **Credential + model layer** (`REM_AI_*`)
3. **Tools core**
4. **Agent loop on LangGraph**
5. **Master + sub-agents + scoped delegation**
6. **3-layer memory (short/long/episodic) + learning loop**
7. **Skills — registry + agentskills.io interop + auto-generation**
8. **Persistence + compaction — durable resume by thread_id**
9. **Streaming + OTel export + activity records**
10. **Cron scheduler + background daemon (default OFF) + batch runner**
11. **Vision/image (config-gated) + attachment ingestion**
12. **Pluggable storage — one protocol, swappable backends**
13. **A2A interop — expose a Master as a peer; consume a peer as a sub-agent**
14. **RemTools toolkits — opt-in codeexec / docker_runner / files / browser / ssh**
15. **Eval harness + examples + per-package READMEs**

Everything is verified offline with a bundled fake chat model — no API key or
network needed to run the suite or the example.

## Package layout (built so far)

```
remadk/                          # CORE package (uv-managed, py>=3.12)
├── pyproject.toml · remadk.toml · .env.example · README.md
└── remadk/
    ├── config/      models.py · sources.py · loader.py   # object > file > env
    ├── observability/ otel.py                            # fail-open span tree
    ├── metrics/     usage.py                              # hot/cold analytics
    ├── models/      resolver.py · factory.py · openrouter.py · discovery.py · caching.py
    ├── tools/       base.py · registry.py · builtin/      # @tool, ctx, finish/ask/status
    ├── agent/       state.py · loop.py · base.py · master.py · subagent.py · delegation.py · result.py
    ├── memory/      base.py · providers.py · short_term.py · long_term.py · episodic.py · learning.py
    ├── skills/      registry.py · agentskills.py · autogen.py · tools.py
    ├── persistence/ checkpoint.py                         # make_checkpointer (memory/sqlite/postgres)
    ├── compaction/  history.py                            # HistoryCompactor
    ├── streaming/   events.py                             # seq events, replay, pluggable sink
    ├── activity/    records.py                            # durable run log + continuity
    ├── observability/ otel.py                             # span tree + bootstrap_observability (OTLP)
    ├── schedule/    cron.py                               # CronScheduler — run a Master on a cron expr
    ├── daemon/      background.py                          # BackgroundDaemon (default OFF; post-work jobs)
    ├── attachments/ ingestion.py · vision.py · imagegen.py # bytes→text→chunks; config-gated vision/image
    ├── storage/     base.py · local.py · composite.py · postgres.py · vector.py · redis.py
    ├── a2a/         card.py · server.py · client.py · transport.py · asgi.py · task.py
    ├── eval/        harness.py                            # EvalCase / run_eval / EvalReport
    ├── runner.py                                          # run_master / run_master_result / run_batch
    └── examples/    master_with_subagents · a2a_peer_demo · eval_suite · remtools_optin
remtools/                        # OPTIONAL package — opt-in toolkits
└── remtools/
    ├── __init__.py                 # register_remtools(agent, allow=[...], sandbox=...)
    ├── _sandbox.py                 # SandboxFS (escape-proof paths) + SandboxCodeExec
    ├── codeexec/   run_code · run_shell                  # folder-bound, no-fail
    ├── docker_runner/ run_in_container                   # hardened; falls back to codeexec
    ├── files/      read_file · write_file · list_dir     # sandbox-confined
    ├── browser/    browse                                # Playwright (extra)
    └── ssh/        ssh_run                               # paramiko (extra; off unless allowed)
```

All 15 plan build-sequence steps are built and tested. The only deferred item is
the **thin VibeCoder bridge** (plan §11) — a `CredentialResolver` over
`resolve_ai_execution` + an `EventSink` onto the existing event bus — intentionally
out of this slice.

## Key design decisions made during the build

- **Build ON LangGraph.** The loop is a `StateGraph` with an `agent` node (model
  round-trip, tools bound via `bind_tools` — which normalises tool-call syntax
  across providers for free) and a `tools` node that executes RemTools against
  the run's `ToolContext`. Conditional edges + budgets guarantee termination.
- **Loop control lives in graph STATE, not in `ToolContext`.** LangGraph copies
  the per-invoke `config` (where `ToolContext` is carried) between nodes, so
  mutations to `ctx` do **not** cross the graph boundary back to the caller.
  `finish`/`ask_user` signals and delegation results are therefore mirrored from
  the live ctx into state inside the `tools` node (where ctx is still the same
  object the tools ran against). Conditional-edge functions read those flags off
  `state` because edges don't receive `config` at all. This was the single most
  important correctness fix in the slice.
- **`mode="single_shot"`** drops the `tools → agent` loop-back (one model turn →
  one tool batch → END) for classifier/formatter/extractor sub-agents — zero
  loop risk. `mode="loop"` is the default, hard-capped by `max_steps` /
  `loop_call_cap`, with a no-progress guard (consecutive all-error tool steps).
- **Single-root invariant** enforced in `run_master`: only a `Master` is a root;
  a bare `Agent` raises `TypeError`.
- **Scoped delegation (RPC zero-context-cost).** `delegate_to_<name>` runs the
  sub-agent in its OWN fresh `ToolContext` seeded with only the task spec (+ an
  optional compressed `global_summary`) — never the master's message history.
  Verified by a test asserting master history never appears in the sub-agent's
  received messages. Full results are kept by ref in
  `ctx.runtime['delegations']` and lifted into state; only a digest is inlined.
- **Config-first.** One typed `RemADKConfig` (Pydantic v2) resolved with
  precedence **object > file (`remadk.toml`/`.yaml`) > env (`REM_AI_*`)**. No
  subsystem reads `os.environ` directly — only `config/sources.py` does.
- **Total observability, fail-open.** The primary surface is an always-on
  in-process span tree (so runs are assertable in tests and fully retraceable on
  failure — exception + args + state context are captured per span), optionally
  mirrored to OTLP. A broken/absent exporter never breaks a run.
- **Generic credentials.** `REM_AI_*` → `ResolvedModel` with tier fallback
  (high→mid→low) and engine deduction (base_url/custom → openai-compatible, so
  Ollama/vLLM/TGI/OpenRouter all ride one path). `CredentialResolver` is a
  Protocol → VibeCoder can later inject `resolve_ai_execution` with no Django dep
  pulled into RemADK.

## Memory + learning (step 6)

3-layer memory, all in-memory by default (zero external deps), pluggable backends:

- **Short-term** (`short_term.py`) — context-window budget; compacts via a hook
  (compaction module is step 8) else trims oldest non-system turns. Rough
  4-chars/token estimate, no tokenizer dep.
- **Long-term** (`long_term.py`) — persistent KV facts/preferences, rendered as a
  `[KNOWN FACTS]` prompt block.
- **Episodic** (`episodic.py` + `providers.py`) — timestamped task records in a
  vector store with cosine semantic retrieval and a hard size cap
  (oldest-evicted, so it never grows unbounded — Hermes's grows unbounded; ours
  doesn't). Default `HashingEmbedder` is a deterministic signed bag-of-words
  hasher → retrieval works offline; swap any `Embedder` for real embeddings.
- **Learning loop** (`learning.py`) — **retrieve-before-execute** turns similar
  past episodes into a `[LEARNED FROM PAST SIMILAR TASKS]` guidance block
  (failures explicitly flagged "avoid"); **write-after** records the new episode.

Wired into `Agent`/`Master` via `learning=` / `long_term=` / `short_term=`:
guidance + facts are injected as system messages at seed time, and an episode is
recorded after every run (including the `run_master` path). A subtle bug fixed
here: an empty memory object has `__len__ == 0` and is therefore **falsy**, so
`provider or Default()` silently discarded a passed-in store — switched those to
`is None` checks.

## Skills + auto-generation (step 7)

- **`registry.py`** — `Skill` (name/description/when_to_use/body/version/license/
  metadata) + `SkillRegistry`. The model sees only the **lean catalog**
  (name + one-line description); the full `body` is fetched on demand via the
  `use_skill` tool → prompt cost stays flat as the library grows. `load_dir`
  recursively imports `*.md` skills (malformed files skipped, not fatal).
- **`agentskills.py`** — agentskills.io interop: parse/serialise the SKILL.md
  shape (YAML frontmatter + markdown body), `import_agentskill` /
  `export_agentskill`. Round-trip verified. Makes the library portable/shareable.
- **`autogen.py`** — `SkillAutogen` distils a reusable skill from a successful
  complex run (model emits a SKILL.md → parsed → registered). Gated by
  `success` + `min_steps`; failures/trivial runs never generate.
- **`tools.py`** — the lazy `use_skill(name)` tool bound to a registry.

Wired into `Agent`/`Master` via `skills=` / `autogen=`: the catalog is injected
as a system message at seed, `use_skill` is auto-registered, and after a
successful run a qualifying episode is distilled into a new skill (fail-open —
distillation never breaks a run).

## Persistence + compaction (step 8)

- **`persistence/checkpoint.py`** — `make_checkpointer(backend)` behind one
  factory so the agent layer never imports a specific saver. `memory` (default,
  sync+async), `sqlite` (durable single file, **sync-only** — async needs an
  aiosqlite-backed saver), `postgres` (opt-in extra). The `checkpointer=` kwarg
  on `Agent`/`Master` is threaded through `ainvoke`/`invoke`/`run_master` and
  **shared down to delegated child threads** via `ctx.extras['checkpointer']`,
  so a sub-agent's `<parent>/<slug>` thread is checkpointed under the same saver.
  Durable resume verified: rebuild the graph from a fresh saver over the same
  SQLite file (= process restart) and the prior state is restored by `thread_id`;
  continuing the same thread accumulates history across invocations.
- **`compaction/history.py`** — `HistoryCompactor` summarises old turns once the
  window crosses `trigger_tokens`: keeps system messages + the most recent
  `keep_recent` turns verbatim, folds everything older into one
  `[SUMMARY OF EARLIER CONVERSATION]` system message. Model summariser when
  supplied; deterministic fallback otherwise (offline-safe). `as_compactor()`
  plugs straight into `ShortTermMemory(compactor=...)`.

Note: the mixed sync(delegation children)/async(master stream) execution model
means a single saver must support both — `memory` and `postgres` do; `sqlite`
is sync-only, hence recommended for `invoke`-path runs.

## Streaming + OTel export + activity records (step 9)

- **`streaming/events.py`** — `EventStream`: monotonic `seq`-numbered events,
  durable (buffered for `replay(since_seq)`) vs transient (sinked, not retained),
  pluggable `EventSink` (`InMemorySink` default, zero deps). Wired into runtime
  via `ctx.emit` — and because `emit` is a plain callable reference it **survives
  LangGraph's per-node config copy** (unlike `ctx` *state* mutations), so events
  emitted inside graph nodes — including nested sub-agent turns — reach the one
  shared stream. Loop nodes emit `llm_turn` (with token attribution) and
  `tool_result`; delegation emits `delegation`; the `status` tool emits `status`.
- **`run_master`** now streams the granular live event tail (each with `seq`) and
  ends with a `result` event carrying `last_seq`; a reconnecting client resumes
  exactly via `stream.replay(last_seq)`.
- **`activity/records.py`** — `ActivityLog` records one `ActivityRecord` per run
  (agent, goal, status running→completed/failed, timing, steps, outcome);
  `by_thread` for continuity. Records + event replay together restore *what
  happened* and the *live tail* after a reconnect.
- **`observability.bootstrap_observability(cfg)`** — builds + installs a `Tracer`
  from `ObservabilityConfig` and wires OTLP export; **fail-open** (an unreachable
  exporter is logged and ignored, never raised — verified). Usage metrics
  (per module/tool/sub-agent/provider, hot/cold) accumulate across runs alongside.

## Cron + background daemon + batch runner (step 10)

- **`schedule/cron.py`** — `CronScheduler` runs a `Master` on a standard 5-field
  cron expression (`minute hour dom month dow`), parsed by a **zero-dep**
  `CronExpr` supporting `*`, ranges, steps (`*/n`, `a-b/n`) and lists; dow `0`/`7`
  both = Sunday; the standard dom∧dow → **union when both restricted** rule. Split
  into a pure `CronExpr.matches(at)` / `due_jobs(at)` core and an async
  `tick(at)` that fires due jobs exactly once per minute (no re-fire within the
  same minute) — so scheduling is provable offline without sleeping. `run_forever`
  is the thin minute-granularity real-clock loop on top, `stop()`-able. Each fire
  goes through `run_master_result`, so checkpoint/activity/streaming all apply.
- **`daemon/background.py`** — `BackgroundDaemon`, **default OFF**: `submit` is a
  no-op until `enabled=True`, so nothing runs off the request path unless the
  operator opts in. A thin zero-dep async work queue: `submit(job)` (coroutine
  factory), `submit_skillgen(episode, autogen, registry)` for the common
  auto-skill-gen job (offloaded via `asyncio.to_thread` so a slow model can't
  block the loop), `await drain()` (deterministic, tests) and `start()`/`stop()`
  (continuous worker that joins the queue on stop). **Fail-open per job** — one
  raising job never kills the worker or its siblings (matches inline-autogen).
  Because jobs run a Master through the normal entrypoints, durable resume is
  unchanged.
- **Batch/parallel runner** — already shipped in step 9's `runner.run_batch`
  (bounded-concurrency fan-out, each task its own checkpointed thread).

## Vision / image / attachments (step 11)

- **`attachments/ingestion.py`** — `AttachmentIngestor` ports VibeCoder's
  `FileIngestionService` idea with **zero Django**: `Attachment` (bytes + mime/
  name, or pre-extracted text) → `IngestedAttachment` (extracted text +
  overlapping `chunk_text` chunks + a short summary). Text/markdown/json/csv/code
  decode natively (no deps); **PDF/DOCX use `pypdf`/`python-docx` only if
  installed and fail soft** to a clear placeholder otherwise — never a crash.
  Summary is model-driven when a model is supplied, deterministic head/stats
  otherwise (offline-safe). The lazy **`read_attachment`** tool exposes ingested
  files to an agent by name (or one chunk at a time) via `ctx.extras['attachments']`
  so a large file never bloats the prompt.
- **`attachments/vision.py`** — `VisionAnalyzer` is **config-gated by
  `features.vision_supported`**: when off, `analyze()` returns a clean *capability
  reported off* result (no crash); when on, it builds a provider-neutral
  multimodal `HumanMessage` (`text` + `image_url` block, image from bytes/data-URI/
  URL/`Attachment`) and invokes the model. Model capability is a separate axis —
  `model_supports_vision` flags a non-vision model as incapable rather than
  erroring. `capability()` reports the full state without running anything.
- **`attachments/imagegen.py`** — `ImageGenerator`, same gated pattern on
  `features.image_gen`: off → reported off; on with a **pluggable `backend`
  callable** (`prompt → bytes | url`) → generates (so no hard image-provider dep);
  on without a backend → clean "no backend" report; backend failure → fail-soft
  result. Bytes and URL returns both handled.

## Pluggable storage (step 12)

One `StorageProvider` protocol unifies **all** persistence — checkpointer,
episodic vector store, long-term KV, activity records, event-replay sink, skill
library — so no database is forced and every axis is swappable independently.

- **`storage/base.py`** — the `StorageProvider` protocol: one factory method per
  axis (`checkpointer` / `kv` / `episodic` / `activity_log` / `event_sink` /
  `skills`). The contract every backend implements.
- **`storage/local.py`** — `LocalStorage`, the default + reference impl, **zero
  external services**: durable JSON `FileKV` (write-through), a `DirSkillRegistry`
  that loads/saves skills as markdown under a dir, bounded in-memory episodic/
  activity/event providers, and a checkpointer that defaults to `memory`
  (async-safe for `run_master`) with `checkpoint="sqlite"` for a durable file on
  the sync `invoke` path.
- **`storage/composite.py`** — `CompositeStorage` wraps a base provider and
  overrides individual axes, so backends **mix** (e.g. Postgres checkpoint +
  Qdrant episodic + local KV/skills) with no change to any consuming subsystem.
- **`storage/{postgres,vector,redis}.py`** — opt-in single-axis overrides that
  subclass `LocalStorage` (unconfigured axes degrade to local): Postgres
  checkpointer; Qdrant/Chroma episodic (RemADK's own embedder → same vectors
  everywhere, only the store changes); Redis KV + cross-process event sink. Each
  raises a **clear, actionable `ImportError`** (e.g. `uv add 'remadk[vector]'`)
  when the extra isn't installed — never an obscure crash.
- **`make_storage(kind, **kw)`** factory + `Master(storage=...)` / `Agent(storage=
  ...)` wiring: a provider supplies the checkpointer automatically, and
  `Master.from_config` builds storage from `cfg.storage` (fail-soft if an extra is
  absent). Proven by running one **backend-agnostic storage suite** identically on
  `LocalStorage` and on `CompositeStorage` (zero code change), a one-axis mix, and
  durable resume over a real SQLite file.

> Note: `postgres`/`vector`/`redis` need their services/extras, so the offline
> suite proves the abstraction (local + composite + mixing) and that selecting an
> absent backend fails cleanly; the live re-run on Postgres+Qdrant is the
> integration check from plan §12.

## A2A interop (step 13)

Agent-to-Agent in both directions, behind the **same** `delegate_to_<name>`
surface — the Master never knows a worker is remote. Transport-agnostic core; an
in-process transport makes the whole thing provable offline, with an opt-in HTTP
path layered on top.

- **`a2a/card.py`** — `AgentCard` + `build_agent_card(master)`: the discovery doc
  served at `/.well-known/agent.json`. One `AgentSkill` per delegable sub-agent
  (plus any skill-registry entries), with capabilities/IO modes — A2A-spec shape.
- **`a2a/task.py`** — the task lifecycle: `TaskState`
  (`submitted→working→completed|failed|canceled`, terminal-locked), `Artifact`
  (text parts, addressable by id → **by-ref** delivery), `Task` (full transition
  history) and an in-memory `TaskStore`.
- **`a2a/server.py`** — `A2AServer` wraps a Master: `handle(method, params)`
  dispatches the A2A JSON-RPC methods (`agent/card`, `message/send`, `tasks/get`,
  `tasks/cancel`), runs the Master via the existing `run_master_result`, and
  drives the task through its states (a run error becomes a **failed task**, not a
  crash).
- **`a2a/transport.py`** — `InProcessTransport` (calls the server object directly,
  zero serialization) and opt-in `HTTPTransport` (JSON-RPC over `httpx`; clean
  `ImportError → uv add 'remadk[a2a]'` when the extra is absent). `run_sync`
  bridges the **sync** delegation path to the async client even from inside the
  Master's running event loop (worker-thread loop when one is already live).
- **`a2a/client.py`** — `A2AClient` (card/send/get/cancel) and **`RemoteAgent`**, a
  remote peer dressed as an `Agent`: it overrides `invoke`/`ainvoke` to round-trip
  a Task instead of running a local graph, returning a `final_summary` so
  `result_text` and the delegation fold-back read it transparently. Register one in
  `Master(sub_agents=[...])` and delegation Just Works.
- **`a2a/asgi.py`** — `make_asgi_app(server)`: a pure ASGI-3 callable (GET card at
  the well-known path, POST JSON-RPC) with **no web-framework dependency** — runs
  under uvicorn in prod and is driven directly (fake scope/receive/send, no port
  bind) in tests.

> Proven offline: card lists sub-agents; a Task runs the full
> `submitted→working→completed` lifecycle and returns an Artifact (inline + by-ref
> fetch); a Master delegates to a `RemoteAgent` and the peer's result folds back
> through the normal delegation path; the ASGI app serves the card and a JSON-RPC
> `message/send` (and reports `method not found`). Live cross-process HTTP via
> `HTTPTransport`/uvicorn is the integration check from plan §12.

## RemTools toolkits (step 14)

The optional sibling package. **Nothing is wired by default** — each agent gets
only what it explicitly allows: `register_remtools(agent, allow=["codeexec",
"files"], sandbox=...)`. Unknown toolkit → `ValueError`; a heavy toolkit whose
extra is missing → clear `ImportError` (what to install). Toolkits, escalating in
power:

- **`_sandbox.py`** — the safety core. `SandboxFS` resolves every path against a
  fixed root and **rejects any escape** (`..` / absolute that lands outside) before
  a file is touched. `SandboxCodeExec` runs python (`-I` isolated) / shell with the
  sandbox as cwd under a **no-fail contract** — non-zero exit, timeout, missing
  interpreter all return a structured `ExecResult`, never an exception.
- **`codeexec/`** — `run_code` / `run_shell`, folder-bound. The default exec path.
- **`docker_runner/`** — `run_in_container`: if Docker is present, a throwaway
  hardened container (`--network none --read-only --cap-drop ALL
  --security-opt no-new-privileges --pids-limit/--memory/--cpus`, tmpfs `/tmp`,
  sandbox bind-mounted at `/work`); if absent, **transparently falls back** to
  `SandboxCodeExec` (result tagged `engine=codeexec-fallback`) so it always works.
- **`files/`** — `read_file` / `write_file` / `list_dir`, all through `SandboxFS`
  (escape → error observation, bounded read size).
- **`browser/`** — `browse` (Playwright, headless body-text). Needs
  `remtools[browser]`; stealth/CAPTCHA explicitly out of scope.
- **`ssh/`** — `ssh_run` (paramiko). The most sensitive toolkit: needs
  `remtools[ssh]` and is **off unless explicitly allowed**.

> Proven offline (`cd remtools && uv run --extra dev pytest` → **12 passed**):
> SandboxFS blocks `../` traversal; `run_code` captures stdout and a non-zero exit
> is structured not raised; `run_shell` executes in the sandbox cwd; files
> round-trip and an escape write is refused (and never lands on disk);
> `docker_runner` falls back to codeexec when Docker is absent; registration
> attaches only the allowed toolkits (ssh/docker absent unless asked); ssh/browser
> raise the clean missing-extra error. Live Docker + Playwright + a real SSH host
> are the integration checks from plan §12.

## Eval harness + examples (step 15)

- **`eval/harness.py`** — a tiny, dependency-free scorer. Declare `EvalCase`s
  (input + `expect_substrings` / `expect_delegations` / a custom `predicate`), hand
  `run_eval` a **per-case Master factory** (each case gets its own scripted fake
  model), and get an `EvalReport` (pass/fail, reasons, latency, `render()` table).
  A crashing or failing case is recorded, never aborts the suite — works unchanged
  against a real model.
- **`examples/`** — all four run offline: `master_with_subagents.py` (Master + 2
  sub-agents, scoped delegation), `a2a_peer_demo.py` (delegate to a remote A2A
  peer through the normal delegation path), `eval_suite.py` (the harness on a
  3-case suite), `remtools_optin.py` (opt-in `codeexec`+`files`, sandboxed write/
  run + a refused escape).
- **READMEs** — `remadk/README.md` (install, quickstart, config, subsystem map,
  examples, test) and `remtools/README.md` (opt-in contract, toolkit/isolation
  table, safety core, demo/test).

> Proven offline: a 3-case suite scores `3/3`; failing substring/delegation cases
> are captured with reasons while the suite continues; both zero-arg and per-case
> factories work. All four example scripts execute end-to-end with no key/network
> (the `remtools` demo runs in the `remtools` venv).

## Verification

`cd remadk && uv run pytest` → **107 passed, 2 skipped**; `cd remtools && uv run
--extra dev pytest` → **12 passed**. The 2 remadk skips are the RemTools surface
tests, which only run when `remtools` is installed in that env (they pass in the
`remtools` venv). Covered:

- config precedence (object/file/env) and no-`os.environ` discipline
- resolver tier fallback, provider defaults, engine deduction, OpenRouter preset
- tool schema inference, error-as-observation, builtin finish/ask_user
- loop: tool→finish, single_shot one-turn, no-progress guard, plain-answer end
- master delegation + result fold-back, **scoped context / no history bleed**,
  single-root invariant, batch runner
- observability nested spans, **failure capture/retrace**, fail-open when
  disabled; usage-metrics rollup + hot/cold categorisation
- RemTools opt-in: unknown toolkit rejected; sandbox escape blocked; codeexec
  no-fail; docker fallback; files confined; ssh/browser off + clean missing-extra
- cron: field parsing (`*`/range/step/list), dow Sunday aliasing, dom∧dow union,
  bad-expr rejection, scheduler fires due job once-per-minute + skips non-matching
- daemon: OFF = no-op (no skill produced), ON = drain generates skill, fail-open
  per job, continuous start/stop worker
- attachments: text extract + overlap chunking, pre-extracted/binary/pdf fail-soft,
  model + deterministic summary, `read_attachment` list/read/chunk
- vision: capability detection, multimodal block build, gated-off + model-incapable
  reported (no crash), enabled analysis; image-gen gated-off/no-backend/bytes/url/
  fail-soft
- storage: backend-agnostic KV/episodic/activity/event/skills suite on local +
  composite (identical), one-axis mix, durable SQLite resume, absent-extra fails clean
- A2A: card lists sub-agents, task lifecycle + artifact (inline/by-ref), cancel
  no-op on terminal, unknown-method error, **Master→RemoteAgent delegation**, ASGI
  well-known card + JSON-RPC send/error
- eval: full-pass suite + pass-rate; failures recorded with reasons (substring /
  delegation) without stopping; per-case and zero-arg factories

Runnable demos: `uv run python examples/{master_with_subagents,a2a_peer_demo,eval_suite}.py`.

## Slice complete — what's next (beyond this slice)

All plan build-sequence steps 1–15 are done. Remaining future work, intentionally
out of scope here:

- **VibeCoder bridge (plan §11)** — thin `remadk_bridge.py`: a `CredentialResolver`
  wrapping `resolve_ai_execution` and an `EventSink` forwarding RemADK events to the
  existing `CentralEventBus`, so fleet agents become RemADK-based while reusing the
  encrypted `GroupCredential` store + WS transport. The `commons_new` builder stays
  untouched.
- **Live-service integration checks (plan §12)** — re-run the storage suite on real
  Postgres+Qdrant+Redis, A2A over real HTTP (`HTTPTransport`/uvicorn), and the
  RemTools Docker/Playwright/SSH paths against live services.

## Notes / risks carried forward

- Two top-level package dirs (`remadk/`, `remtools/`) intentionally violate
  CLAUDE.md's no-top-level rule — per the locked user decision for reusable
  framework packages. `.venv/`, `*.egg-info/`, `dist/` are already covered by the
  root `.gitignore`/`.dockerignore` at any depth.
- The editable install does not place an import path in site-packages on this
  setup; the test config uses `pythonpath = ["."]` so the suite imports the
  in-tree package (same as `uv run python` from the package root).
- LangGraph version churn is isolated to `agent/loop.py` (the only module that
  touches `StateGraph`/`ToolNode`-style internals).
