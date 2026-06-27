# RemADK — API & Usage Reference

> **What this is.** A complete, function-by-function reference for the `remadk`
> package: every public class, function, and tool you can import and call, with
> exact signatures, defaults, and runnable examples. Read top-to-bottom to learn
> the framework, or jump to a subsystem to look up one call.
>
> **Companion docs.**
> [`remadk-overview.md`](./remadk-overview.md) explains *how the pieces fit*
> (architecture, the run loop, design decisions).
> [`remadk-framework.md`](./remadk-framework.md) is the build history + per-step
> verification. For the opt-in heavy toolkits, see
> [`../../remtools/docs/remtools-reference.md`](../../remtools/docs/remtools-reference.md).
>
> Everything below runs **offline** with the bundled fake chat model — no API
> key or network required.

---

## Table of contents

1. [Install & 60-second start](#1-install--60-second-start)
2. [Mental model](#2-mental-model)
3. [The public import surface](#3-the-public-import-surface)
4. [Running agents — `runner`](#4-running-agents--runner)
5. [Agents & Master — `agent`](#5-agents--master--agent)
6. [Tools — `tools`](#6-tools--tools)
7. [Configuration — `config`](#7-configuration--config)
8. [Models & credentials — `models`](#8-models--credentials--models)
9. [Memory & learning — `memory`](#9-memory--learning--memory)
10. [Skills — `skills`](#10-skills--skills)
11. [Persistence & compaction](#11-persistence--compaction)
12. [Streaming, activity & observability](#12-streaming-activity--observability)
13. [Scheduling & background — `schedule`, `daemon`](#13-scheduling--background--schedule-daemon)
14. [Attachments, vision & images — `attachments`](#14-attachments-vision--images--attachments)
15. [Pluggable storage — `storage`](#15-pluggable-storage--storage)
16. [A2A interop — `a2a`](#16-a2a-interop--a2a)
17. [Workflows — `workflow`](#17-workflows--workflow)
18. [MCP — `mcp`](#18-mcp--mcp)
19. [Evaluation — `eval`](#19-evaluation--eval)
20. [Recipes](#20-recipes)

---

## 1. Install & 60-second start

```bash
cd remadk
uv sync                      # core (offline-capable)
uv sync --extra openai       # + a real provider client (or anthropic / google / groq)
uv run pytest                # offline; no key/network
```

Optional extras: `anthropic`, `openai`, `google`, `groq` (providers);
`postgres`, `vector`, `chroma`, `redis` (storage); `otlp` (tracing export);
`attachments`, `mcp`, `supervisor`, `a2a`.

```python
import asyncio
from remadk import Agent, Master, run_master_result
from remadk.config import load_config

# Credentials/model come from REM_AI_* env, a remadk.toml, or a config object.
master = Master.from_config(load_config(), name="orchestrator", sub_agents=[
    Agent("researcher"), Agent("writer"),
])

res = asyncio.run(run_master_result(master, "Explain why the sky is blue"))
print(res["text"])
```

No API key? Pass `model=` a scripted fake model (see [§8](#8-models--credentials--models)).

---

## 2. Mental model

| Concept | What it is |
|---------|-----------|
| **`Agent`** | A single LLM worker: its own tools, model level, loop behaviour, optional nested sub-agents. **Cannot be a root.** |
| **`Master`** | An `Agent` that orchestrates sub-agents. The **only** thing allowed to be a root run (single-root invariant). |
| **`ToolContext` (`ctx`)** | Per-run state carried into every tool: `runtime` scratch dict, `emit` callback, `finished`/`pending_question` loop signals, `extras` host bindings. |
| **`RemTool`** | A `@tool`-decorated callable. Schema inferred from the signature, bound to the model via `bind_tools` (provider-neutral). |
| **Delegation** | `delegate_to_<name>` — the Master hands a *scoped* task to a sub-agent in its **own fresh `ToolContext`** (no master history bleed). |
| **`Skill`** | A named on-demand playbook (SKILL.md shape). The model sees only the catalog; it fetches a body via `use_skill`. |

The run loop is a LangGraph `StateGraph`:

```
START → agent ──(tool_calls?)──→ tools ──(loop back)──→ agent → … → END
              └─(plain answer)──────────────────────────────────→ END
```

- **`loop`** (default) — full agentic cycle, hard-capped by `max_steps` /
  `loop_call_cap` + a no-progress guard.
- **`single_shot`** — one model turn → one tool batch → END. For
  classifier/formatter/extractor sub-agents (zero loop risk).

---

## 3. The public import surface

Everything in this list is importable directly from `remadk`:

```python
from remadk import (
    # agents & running
    Agent, Master, SubAgentRegistry, Supervisor, run_master, run_master_result, run_batch,
    make_planner, get_plan, result_text,
    # tools
    tool, RemTool, ToolContext, ToolResult,
    # config
    load_config, RemADKConfig,
    # memory
    ShortTermMemory, LongTermMemory, EpisodicMemory, LearningLoop,
    # skills
    Skill, SkillRegistry, SkillAutogen, import_agentskill,
    # persistence / compaction
    make_checkpointer, HistoryCompactor,
    # streaming / activity / observability
    EventStream, InMemorySink, ActivityLog, get_activity_log, bootstrap_observability,
    # scheduling / background
    CronScheduler, CronExpr, CronJob, BackgroundDaemon,
    # attachments / vision / image
    Attachment, AttachmentIngestor, IngestedAttachment, attach_to_ctx, read_attachment_tool,
    VisionAnalyzer, ImageGenerator,
    # storage
    StorageProvider, LocalStorage, CompositeStorage, make_storage,
    # a2a
    A2AServer, A2AClient, RemoteAgent, AgentCard, build_agent_card, make_asgi_app,
    Task, TaskState, Artifact,
    # workflow / mcp / eval
    Chain, WorkflowGraph, connect_mcp, EvalCase, EvalReport, run_eval,
)
```

---

## 4. Running agents — `runner`

The only sanctioned entrypoints. **Single-root invariant:** passing a bare
`Agent` (not a `Master`) raises `TypeError`.

### `run_master(master, user_input, *, ...) -> AsyncIterator[dict]`

```python
async def run_master(
    master: Master,
    user_input: str | list,
    *,
    thread_id: str = "",          # blank -> auto "sess-<run_id>"
    run_id: str = "",             # blank -> random 12-hex
    checkpointer: Any = None,     # overrides master.checkpointer for this run
    global_summary: str = "",     # compressed context seeded to sub-agents
    ctx: ToolContext | None = None,
    stream: EventStream | None = None,    # pass to share one stream across runs
    activity: ActivityLog | None = None,  # pass to share one audit log
) -> AsyncIterator[dict]
```

Yields the live event tail then a final `result`. Each event carries a monotonic
`seq` so a reconnecting client resumes via `stream.replay(since_seq)`.

```python
async for ev in run_master(master, "Explain why the sky is blue", thread_id="demo-1"):
    if ev["type"] == "event":
        e = ev["event"]
        print(f"[{e['seq']}] {e['type']} {e['payload']}")
    elif ev["type"] == "result":
        print("RESULT:", ev["text"])
        for name, info in ev["delegations"].items():
            print(f" - {name}: {info['result']}")
```

The `result` event: `{"type": "result", "run_id", "thread_id", "text",
"delegations", "last_seq", "state"}`.

### `run_master_result(master, user_input, **kw) -> dict`

Convenience: drains the stream and returns just the final result dict. Accepts
all `run_master` kwargs.

```python
res = await run_master_result(master, "Summarise the meeting notes")
print(res["text"])
```

### `run_batch(master, inputs, *, max_concurrency=4, checkpointer=None) -> list[dict]`

Bounded-concurrency fan-out; each task gets its own checkpointed thread
(`batch-<i>`).

```python
results = await run_batch(master, ["task A", "task B", "task C"], max_concurrency=2)
```

---

## 5. Agents & Master — `agent`

### `class Agent`

A sub-agent. Constructing one does **not** start a runtime.

```python
Agent(
    name: str,
    *,
    tools: list[RemTool] | None = None,
    sub_agents: list[Agent] | None = None,
    system_prompt: str = "",
    model: Any = None,                       # a LangChain BaseChatModel (or fake)
    resolver: CredentialResolver | None = None,
    level: Literal["high","mid","low"] | None = None,
    mode: Literal["loop","single_shot","chain"] = "loop",
    max_steps: int = 24,
    reflection: bool = False,
    learning: LearningLoop | None = None,
    long_term: LongTermMemory | None = None,
    short_term: ShortTermMemory | None = None,
    skills: SkillRegistry | None = None,
    autogen: SkillAutogen | None = None,
    checkpointer: Any = None,
    storage: Any = None,                     # a StorageProvider supplies the checkpointer
    tracer: Tracer | None = None,
    metrics: UsageMetrics | None = None,
)
```

A model must be reachable one of three ways: pass `model=`, pass `resolver=`, or
run under a `Master` that provides a default resolver. Otherwise
`resolve_model()` raises `ValueError`.

Key methods:

| Method | Purpose |
|--------|---------|
| `add_tools(tools) -> Agent` | Append tools (also used by `register_remtools` and delegation). |
| `build_registry() -> ToolRegistry` | builtin + user + skill + delegation tools. |
| `resolve_model(default_resolver=None) -> Any` | Explicit model, own resolver, or default. |
| `build_graph(*, checkpointer=None, default_resolver=None) -> Any` | The compiled LangGraph loop. |
| `await ainvoke(user_input, *, ctx=None, thread_id="", run_id="", checkpointer=None, default_resolver=None) -> dict` | Async run to completion → final graph state. Leaf use. |
| `invoke(...) -> dict` | Synchronous run (used when a delegation tool drives a sub-agent). |

> For top-level runs use `run_master` / `run_master_result`, **not** `invoke`
> directly — those enforce the single-root invariant and wire streaming/activity.

### `class Master(Agent)`

The one root. `is_root = True`.

```python
Master(
    name: str,
    *,
    sub_agents: list[Agent] | None = None,
    tools: list[RemTool] | None = None,
    system_prompt: str = "",
    model: Any = None,
    resolver: CredentialResolver | None = None,
    mode: str = "loop",
    max_steps: int = 24,
    reflection: bool = False,
    features: FeatureFlags | None = None,
    # convenience flags, mirrored into FeatureFlags when features= is omitted:
    vision_supported: bool = False,
    allow_background: bool = False,
    a2a: bool = False,
    memory: str = "short",
    learning: Any = None, long_term: Any = None, short_term: Any = None,
    skills: Any = None, autogen: Any = None,
    checkpointer: Any = None, storage: Any = None,
)
```

**`Master.from_config(cfg, *, name="master", sub_agents=None, tools=None, model=None, system_prompt="")`**
builds a Master wired from a validated `RemADKConfig` — resolver from
`cfg.credentials`, loop/features from `cfg`, and storage from `cfg.storage`
(fails soft to checkpointer-less if a backend extra is absent).

```python
master = Master.from_config(load_config(), name="orchestrator",
                            sub_agents=[Agent("researcher"), Agent("writer")])
```

`seed_runtime(ctx, *, thread_id, global_summary="")` primes the root ctx so
delegation can build child threads — `run_master` calls it for you.

### `class Supervisor` — parallel fan-out

Runs named sub-agents on **independent** tasks concurrently (`asyncio.gather`).
Use when tasks don't depend on each other; use a `Master` when the model should
decide the delegation order.

```python
from remadk import Supervisor

sup = Supervisor([Agent("a"), Agent("b")])
sup.names()                      # ["a", "b"]
out = await sup.run({"a": "task for a", "b": "task for b"})
# {"a": "<result>", "b": "<result>"}  (keys are slugs)
```

`Supervisor(agents, *, resolver=None)`;
`await run(assignments, *, thread_id="", run_id="", ctx=None) -> dict[str,str]`
where `assignments` is `{name: task}` or an iterable of `(name, task)` pairs.

### Planner — `make_planner` / `get_plan`

An `Agent` preconfigured to emit a validated, topologically-ordered task plan.

```python
from remadk import make_planner, get_plan
from remadk.tools.base import ToolContext

planner = make_planner(model=my_model)        # max_steps=4 by default
ctx = ToolContext()
await planner.ainvoke("Plan a 3-step launch", ctx=ctx)
tasks = get_plan(ctx)            # [{"id","title","deps",...}, ...] (empty if none)
```

`make_planner(*, name="planner", model=None, resolver=None, level=None,
mode="loop", max_steps=4, system_prompt=PLANNER_PROMPT, **kwargs) -> Agent`.
The planner records its plan with the built-in `record_plan` tool;
`validate_plan(tasks)` (importable from `remadk.agent.planner`) normalises +
validates a raw list and raises `ValueError` on empty/missing-title/duplicate/
unknown-dep/cycle.

### `SubAgentRegistry` & `result_text`

`SubAgentRegistry(agents=None)` — `add`, `get(key)`, `names()`, `all()`,
`len()`. A `Master` builds one internally as `master.registry`. `slug(name)`
(from `remadk.agent.subagent`) gives the tool-name-safe slug used for
`delegate_to_<slug>`.

`result_text(state) -> str` derives the human-facing answer from a finished
graph state (`final_summary`, else the last AI message text).

---

## 6. Tools — `tools`

### The `@tool` decorator

Turn any function into a `RemTool`. The first parameter may be `ctx:
ToolContext` (auto-detected and injected); the rest become the JSON schema,
inferred from type hints.

```python
from remadk import tool, ToolContext, ToolResult

@tool
def add(ctx, a: int, b: int) -> str:        # ctx auto-injected
    return str(a + b)

@tool(name="lookup", description="Look up a record by id.")
def lookup(record_id: str) -> ToolResult:   # no ctx is fine too
    row = db.get(record_id)
    return ToolResult.success(str(row)) if row else ToolResult.error("not found")
```

`tool(_func=None, *, name=None, description=None, parameters=None)`. When
`description` is omitted it uses the first docstring line; when `parameters` is
omitted the schema is inferred. Return a `str` (wrapped as success), a
`ToolResult`, or `None` (empty success).

### `ToolContext` (dataclass)

The shared per-run state every tool receives.

| Field | Type | Meaning |
|-------|------|---------|
| `emit` | `Callable[[dict], None]` | Push an event onto the run's stream. |
| `runtime` | `dict` | Free-form scratch shared across tools in one run. |
| `extras` | `dict` | Host bindings (sandbox, checkpointer, attachments, resolver…). |
| `pending_question` | `dict \| None` | Set by `ask_user` to pause the loop. |
| `finished` | `bool` | Set by `finish` to end the run. |
| `final_summary` | `str` | The answer text set by `finish`. |

### `ToolResult` (dataclass)

`ToolResult(ok, content, meta={})`. Build with `ToolResult.success(content,
**meta)` / `ToolResult.error(content, **meta)`. `content` is the observation
string fed back to the model.

### `RemTool` & `ToolRegistry`

`RemTool` wraps `func` with `name`, `description`, `parameters`, `takes_ctx`.
`invoke(ctx, args) -> ToolResult` runs it — **any exception becomes an error
observation, never a crash**. `to_openai_schema()` gives the function-call schema.

`ToolRegistry(tools=None)`: `register`, `add_many`, `get(name)`, `names()`,
`all()`, `openai_schemas()` (for `model.bind_tools`), `len`, `in`.

### Built-in tools (on every agent)

| Tool | Signature | Effect |
|------|-----------|--------|
| `finish` | `finish(ctx, summary: str)` | End the run; `summary` becomes the answer. |
| `ask_user` | `ask_user(ctx, question: str)` | Pause for one clarifying question (HITL gate). |
| `status` | `status(ctx, note: str)` | Emit a progress note (no side effects). |

`builtin_tools()` returns `[finish, ask_user, status]`.

---

## 7. Configuration — `config`

One typed `RemADKConfig` (Pydantic v2) drives every subsystem. Resolution
precedence: **explicit object > config file (`remadk.toml`/`.yaml`) > env
(`REM_AI_*`)**. Only `config/sources.py` reads `os.environ`.

### `load_config(...) -> RemADKConfig`

```python
from remadk.config import load_config

cfg = load_config()                                  # env + ./remadk.toml
cfg = load_config(config_file="prod.toml")           # explicit file
cfg = load_config({"loop": {"max_steps": 8}})        # dict overrides
```

`load_config(obj=None, *, config_file=None, environ=None, search_dir=".")`.

### `RemADKConfig` fields

| Section | Field (default) |
|---------|-----------------|
| `credentials` | `provider="openai_compatible"`, `api_key`, `base_url`, `engine`, `model`, `model_high/mid/low`, `default_level="mid"`, `temperature=None`, `streaming=True` |
| `memory` | `enabled=True`, `kind∈{none,short,long,episodic}="short"`, `max_context_tokens=24000` |
| `storage` | `backend∈{local,postgres,memory}="local"`, `url=None`, `path=".remadk"` |
| `observability` | `enabled=True`, `service_name="remadk"`, `otlp_endpoint=None`, `usage_metrics=True` |
| `loop` | `mode∈{loop,single_shot,chain}="loop"`, `max_steps=24`, `loop_call_cap=50`, `no_progress_limit=3` |
| `features` | `vision_supported=False`, `image_gen=False`, `allow_background=False`, `a2a=False`, `reflection=False` |

`model_config = {"extra": "forbid"}` — unknown keys are rejected.

### Environment variables (`REM_AI_*`)

```bash
REM_AI_PROVIDER=openai_compatible    # anthropic | openai | google | groq | openai_compatible
REM_AI_API_KEY=...
REM_AI_BASE_URL=https://openrouter.ai/api/v1   # any custom URL => openai-compatible engine
REM_AI_MODEL=...                     # single pinned model, OR a tier split:
REM_AI_MODEL_HIGH=... REM_AI_MODEL_MID=... REM_AI_MODEL_LOW=...
REM_AI_DEFAULT_LEVEL=mid
REM_AI_TEMPERATURE=0.0               # unset => temperature omitted entirely
REM_OTEL_SERVICE_NAME=remadk
REM_OTEL_ENDPOINT=http://localhost:4318/v1/traces
REM_STORAGE_BACKEND=local            # local | postgres | memory
REM_STORAGE_URL=postgresql://...
```

One key on `REM_AI_API_KEY` + `REM_AI_BASE_URL` covers OpenRouter / Ollama /
vLLM / TGI — they all ride the openai-compatible path.

---

## 8. Models & credentials — `models`

You rarely build models by hand — `Master.from_config` wires a resolver. But for
tests and custom paths:

### `make_fake_chat_model(script) -> BaseChatModel`

```python
from remadk.models.factory import make_fake_chat_model
from langchain_core.messages import AIMessage

def _call(name, args, cid):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": cid}])

model = make_fake_chat_model([
    _call("delegate_to_researcher", {"task": "research"}, "d1"),
    _call("finish", {"summary": "done"}, "f"),
])
```

Returns scripted turns in order (last repeats once exhausted); `bind_tools` is a
no-op returning self. This is how every example/test runs offline.

### `build_chat_model(resolved) -> BaseChatModel`

Builds a real LangChain client for a `ResolvedModel`. Engines:
`openai_compatible`/`vllm`/`openai`, `anthropic`, `google`, `groq`. Missing
provider extra → `ImportError` with an install hint; unknown engine →
`ValueError`.

### Credential resolution — `models.resolver`

```python
from remadk.models.resolver import ConfigResolver, EnvResolver, ResolvedModel

resolver = ConfigResolver(load_config().credentials)
rm = resolver.resolve("high")          # ResolvedModel
# EnvResolver() == ConfigResolver(load_config().credentials), importable alone
```

`CredentialResolver` is a `Protocol` (`resolve(level=None) -> ResolvedModel`), so
a host can inject its own resolver without RemADK depending on it. Tier
selection: an explicit `model` pins all levels; otherwise the requested tier with
graceful `low→mid→high` fallback, then `DEFAULT_TIER_MODELS` per provider.
`deduce_engine(provider, base_url, explicit)` picks the client engine (custom
`base_url` ⇒ `openai_compatible`).

---

## 9. Memory & learning — `memory`

Three independent layers, all in-memory by default (zero external deps),
pluggable. Wire any of them onto an `Agent`/`Master` via `short_term=` /
`long_term=` / `learning=`.

### `ShortTermMemory` — context-window budget

```python
from remadk import ShortTermMemory
stm = ShortTermMemory(max_tokens=24_000, compactor=None)
stm.fits(messages)              # bool
window = stm.manage(messages)   # compact via hook, else trim oldest non-system turns
```

`estimate_tokens(messages)` is the rough 4-chars/token estimate used internally
(no tokenizer dependency).

### `LongTermMemory` — persistent KV facts

```python
from remadk import LongTermMemory
ltm = LongTermMemory()                  # or LongTermMemory(provider=my_kv)
ltm.remember("user.tz", "Asia/Kolkata")
ltm.recall("user.tz")                   # "Asia/Kolkata"
ltm.facts()                             # {"user.tz": "..."}
ltm.as_prompt_block()                   # "[KNOWN FACTS] ..." (injected as a system msg)
```

### `EpisodicMemory` — task-record vector store

```python
from remadk import EpisodicMemory
em = EpisodicMemory()                   # or EpisodicMemory(provider=...)
ep = em.record("scaffold an API", outcome="ok", success=True, steps=6, tools_used=["write_file"])
hits = em.retrieve("build an API", k=3) # [(Episode, score), ...] cosine, size-capped
```

Default embedder is a deterministic hashing embedder → retrieval works offline.
Swap any `Embedder` (`embed(text) -> list[float]`) for real embeddings. An
`Episode` (`remadk.memory.base`) holds `goal, outcome, success, steps,
tools_used, tags, meta, id, created_at` and `one_line()`.

### `LearningLoop` — retrieve-before, write-after

```python
from remadk import EpisodicMemory, LearningLoop
loop = LearningLoop(EpisodicMemory(), k=3, min_score=0.05)
agent = Agent("worker", learning=loop)  # injects guidance + records each run
```

`guidance(goal)` returns a `[LEARNED FROM PAST SIMILAR TASKS]` block (failures
flagged "avoid"); `record(goal, *, outcome, success, steps, tools_used)` writes
the new episode. When wired onto an agent, both happen automatically — guidance
at seed time, the episode after each run.

---

## 10. Skills — `skills`

A skill is a reusable playbook (agentskills.io shape). The model sees only the
**lean catalog** (name + one-line description); the body is fetched on demand via
the auto-registered `use_skill` tool, so prompt cost stays flat as the library
grows.

### `Skill` & `SkillRegistry`

```python
from remadk import Skill, SkillRegistry

reg = SkillRegistry([
    Skill(name="deploy", description="How to deploy the service",
          when_to_use="when asked to ship", body="1. build\n2. push\n3. verify"),
])
reg.catalog()              # lean catalog block for the system prompt
reg.load_dir("./skills")   # import every *.md skill (recursive); returns count
agent = Agent("ops", skills=reg)   # catalog injected; use_skill auto-registered
```

`Skill(name, description, body="", when_to_use="", version="1.0.0", license=None,
metadata={})`. `SkillRegistry`: `register`, `get(name)`, `names()`, `all()`,
`catalog()`, `load_dir(path)`, `len`.

### agentskills.io interop

```python
from remadk import import_agentskill
from remadk.skills.agentskills import export_agentskill, parse_skill_markdown, to_skill_markdown

skill = import_agentskill("./SKILL.md")        # path or raw markdown string
text  = export_agentskill(skill, "./out.md")   # also writes when path given
```

### `SkillAutogen` — distil a skill from a successful run

```python
from remadk import SkillAutogen
autogen = SkillAutogen(model, min_steps=3)
agent = Agent("worker", skills=reg, autogen=autogen)
# After a successful, complex run a new skill is distilled + registered (fail-open).
```

`distill(goal, transcript) -> Skill`; `from_episode(episode) -> Skill | None`;
`maybe_generate(episode, registry) -> Skill | None` (distil + register when it
qualifies, else no-op).

---

## 11. Persistence & compaction

### `make_checkpointer(backend="memory", *, path=None, conn_string=None)`

```python
from remadk import make_checkpointer
cp = make_checkpointer("sqlite", path="state.db")     # durable, sync-only
master = Master("orchestrator", checkpointer=cp, ...)
```

Backends: `memory` (default, sync+async), `sqlite` (durable file, **sync-only**
— use on the `invoke` path), `postgres` (needs the `postgres` extra). Unknown
backend → `ValueError`. The checkpointer is **shared down to delegated child
threads**, so sub-agents checkpoint under the same saver; resume by `thread_id`
survives a process restart.

### `HistoryCompactor`

Folds old turns into one `[SUMMARY OF EARLIER CONVERSATION]` system message once
the window crosses `trigger_tokens`.

```python
from remadk import HistoryCompactor, ShortTermMemory
hc = HistoryCompactor(model=my_model, keep_recent=4, trigger_tokens=24_000, max_summary_chars=1_200)
stm = ShortTermMemory(compactor=hc.as_compactor())     # plugs straight in
```

`compact(messages) -> list` is a no-op until `trigger_tokens` is crossed; model
summariser when supplied, deterministic fallback otherwise (offline-safe).

---

## 12. Streaming, activity & observability

### `EventStream` & `InMemorySink`

```python
from remadk import EventStream, InMemorySink

stream = EventStream(InMemorySink())
stream.bind(run_id="r1", thread_id="t1")
res = await run_master_result(master, "go", stream=stream)
for ev in stream.replay(0):            # durable events with seq > 0
    print(ev.seq, ev.type, ev.payload)
```

`EventStream(sink=None)`: `bind(*, run_id="", thread_id="")`, `emit(event_dict)
-> Event`, `replay(since_seq=0) -> list[Event]`, `events` (property),
`last_seq()`. Loop nodes emit `llm_turn` (with token attribution) and
`tool_result`; delegation emits `delegation`; `status` emits `status`. An
`Event` has `seq, type, payload, run_id, thread_id, ts, durable` and `to_dict()`.
`EventSink` is a `Protocol` (`put(event)`); `InMemorySink` collects into
`.events`.

### `ActivityLog` — one record per run

```python
from remadk import ActivityLog, get_activity_log
log = get_activity_log()               # process-wide default, or ActivityLog()
res = await run_master_result(master, "go", activity=log)
log.by_thread("t1")                    # continuity across runs on a thread
```

`start(*, run_id, agent, thread_id="", goal="")`, `finish(run_id, *,
status="completed", steps=0, outcome="")`, `get`, `by_thread`, `all`, `len`. A
record holds `run_id, agent, thread_id, goal, status, steps, outcome,
started_at, ended_at, meta`.

### Observability — `bootstrap_observability`

Always-on, fail-open in-process span tree; optional OTLP mirror.

```python
from remadk import bootstrap_observability
tracer = bootstrap_observability(load_config().observability)   # wires OTLP if set
root = tracer.last_root()              # inspect the span tree (assertable in tests)
```

`bootstrap_observability(cfg) -> Tracer`. The default tracer is `get_tracer()`;
open spans with `tracer.span(name, *, kind="internal", run_id="", thread_id="",
**attrs)` (a context manager). A broken/absent exporter never breaks a run. Usage
metrics (per module/tool/sub-agent/provider, hot/cold) accumulate via
`metrics.usage`.

---

## 13. Scheduling & background — `schedule`, `daemon`

### `CronScheduler`

Run a Master on a standard 5-field cron expression (`minute hour dom month dow`).

```python
from remadk import CronScheduler
sched = CronScheduler()
sched.add("nightly", "0 2 * * *", master, "run the nightly digest")
results = await sched.tick()           # fire everything due now, once
# await sched.run_forever(poll_seconds=60.0)   # real-clock loop; sched.stop() to end
```

`add(name, cron_expr, master, user_input, **run_kwargs) -> CronJob`, `remove`,
`jobs` (property), `due_jobs(at)`, `await tick(at=None)`, `await run_forever(*,
clock=..., poll_seconds=60.0)`, `stop()`. `CronExpr.parse(expr)` supports `*`,
ranges, steps (`*/n`, `a-b/n`), lists; dow `0`/`7` = Sunday; the standard dom∧dow
union rule. Each fire goes through `run_master_result`, so
checkpoint/activity/streaming all apply.

### `BackgroundDaemon` — **default OFF**

```python
from remadk import BackgroundDaemon
d = BackgroundDaemon(enabled=True)     # OFF by default: submit() is a no-op
d.submit(lambda: some_coroutine())     # returns True when enabled
await d.drain()                        # run queued jobs, fail-open per job
```

`submit(job) -> bool`, `submit_skillgen(episode, autogen, registry) -> bool`,
`await drain()`, `start()`, `await stop()`, `pending` (property). One raising job
never kills the worker.

---

## 14. Attachments, vision & images — `attachments`

### Ingestion

```python
from remadk import Attachment, AttachmentIngestor, attach_to_ctx, read_attachment_tool
from remadk.tools.base import ToolContext

ing = AttachmentIngestor(chunk_size=2000, overlap=200, model=my_model)
items = ing.ingest_many([Attachment(name="spec.pdf", data=pdf_bytes)])

ctx = ToolContext()
attach_to_ctx(ctx, items)                       # now read_attachment can reach them
agent = Agent("reader", tools=[read_attachment_tool()])
```

`Attachment(name, mime="", data=None, text=None)` →
`IngestedAttachment(name, mime, text, chunks, summary, meta)`.
`AttachmentIngestor(*, chunk_size=2000, overlap=200, summary_chars=400,
summarizer=None, model=None)`: `extract_text` (best-effort, never raises),
`summarize`, `ingest`, `ingest_many`. Text/md/json/csv/code decode natively;
PDF/DOCX use `pypdf`/`python-docx` only if installed (the `attachments` extra),
failing soft to a placeholder. The `read_attachment` tool reads by name / one
chunk at a time so a large file never bloats the prompt.

### Vision — config-gated

```python
from remadk import VisionAnalyzer
va = VisionAnalyzer(my_model, vision_supported=True)
res = va.analyze(image_bytes, prompt="What's in this image?")
res.ok, res.capable, res.content
```

`VisionAnalyzer(model=None, *, vision_supported=False, model_name="")`, plus
`from_features(model, features)`. When `vision_supported` is off, `analyze`
returns a clean "capability off" `VisionResult` — never a crash. `capability()`
reports state without running. Image input accepts a URL, bytes, or `Attachment`.

### Image generation — config-gated

```python
from remadk import ImageGenerator
gen = ImageGenerator(backend=my_backend_callable, image_gen=True)
out = gen.generate("a red bicycle")
out.ok, out.generated, out.data, out.content
```

`ImageGenerator(backend=None, *, image_gen=False)` + `from_features(backend,
features)`. Off → reported off; on without a backend → clean "no backend"; a
backend (`prompt -> bytes | url`) failure → fail-soft result.

---

## 15. Pluggable storage — `storage`

One `StorageProvider` protocol unifies **all** persistence — checkpointer,
episodic store, long-term KV, activity log, event sink, skills — one factory
method per axis. Pass a provider as `storage=` and it supplies the checkpointer
automatically.

### `make_storage(kind="local", **kwargs) -> StorageProvider`

```python
from remadk import make_storage
storage = make_storage("local", path=".remadk")          # SQLite + filesystem
master = Master("orchestrator", storage=storage, ...)
```

Kinds: `local`/`memory` → `LocalStorage`; `postgres` → `PostgresStorage` (needs
`conn_string` + the `postgres` extra); `vector` → `VectorStorage` (qdrant/chroma
extra); `redis` → `RedisStorage`. Unknown kind → `ValueError`. Each backend
raises a **clear, actionable `ImportError`** (e.g. `uv add 'remadk[vector]'`)
when its extra is missing.

### `LocalStorage` (default) & `CompositeStorage` (mix backends)

```python
from remadk import LocalStorage, CompositeStorage
base = LocalStorage(".remadk", checkpoint="sqlite")
# Mix: Postgres checkpoint + Qdrant episodic + local KV/skills
mixed = CompositeStorage(base, checkpointer=pg_saver,
                         episodic_factory=qdrant_factory)
```

`LocalStorage(path=".remadk", *, checkpoint="memory", checkpoint_path=None)`.
`CompositeStorage(base=None, *, checkpointer=None, kv=None,
episodic_factory=None, activity_log=None, event_sink=None, skills=None)` —
overrides win, everything else delegates to `base`. The `StorageProvider`
protocol axes: `checkpointer()`, `kv()`, `episodic(*, embedder=None,
max_size=500)`, `activity_log()`, `event_sink()`, `skills()`.

---

## 16. A2A interop — `a2a`

Agent-to-Agent in both directions, behind the **same** `delegate_to_<name>`
surface — the Master never knows a worker is remote.

### Expose a Master as a peer

```python
from remadk import A2AServer, make_asgi_app
server = A2AServer(my_master, url="http://my-agent.local/")
card = server.agent_card()                      # served at /.well-known/agent.json
asgi_app = make_asgi_app(server)                # pure ASGI-3, no web framework; run under uvicorn
```

`A2AServer(master, *, url="", version="0.1.0")`: `agent_card() -> dict`, `await
handle(method, params)` dispatching `agent/card`, `message/send`, `tasks/get`,
`tasks/cancel`. A run error becomes a **failed task**, not a crash.

### Consume a peer as a sub-agent

```python
from remadk import RemoteAgent
remote = RemoteAgent.from_server("math_peer", server)   # in-process, offline
orchestrator = Master("orchestrator", sub_agents=[remote], ...)
# Master delegates to it via delegate_to_math_peer — identical to a local sub-agent.
```

`RemoteAgent(name, client, *, card=None)` (subclasses `Agent`), with
`from_server(name, server)`. `A2AClient(transport)` with `in_process(server)`,
`await agent_card()`, `await send_task(text, *, task_id="", inline=True)`, `await
get_task(task_id)`, `await cancel_task(task_id)`. For real HTTP, use
`HTTPTransport` (the `a2a` extra) instead of the in-process transport.

### Cards & tasks

`build_agent_card(master, *, url="", version="0.1.0") -> AgentCard` (one
`AgentSkill` per delegable sub-agent + registry). `Task`/`TaskState`/`Artifact`
model the lifecycle `submitted→working→completed|failed|canceled` (terminal-
locked) with `Artifact.text(...)` by-ref delivery.

---

## 17. Workflows — `workflow`

Deterministic (non-LLM-routed) orchestration when you already know the shape.

### `Chain` — ordered pipeline

```python
from remadk import Chain
chain = Chain([Agent("extract"), Agent("summarise"), lambda s: s.upper()])
out = await chain.run("raw input")              # output of the last step (str)
```

`Chain(steps)` (a step is an `Agent` or `str -> Any` callable; empty → `ValueError`),
`await run(user_input, *, thread_id="", run_id="", resolver=None, ctx=None) -> str`.

### `WorkflowGraph` — DAG

```python
from remadk import WorkflowGraph
g = (WorkflowGraph()
     .add("a", Agent("a"))
     .add("b", Agent("b"), deps=["a"])
     .add("c", Agent("c"), deps=["a", "b"]))
out = await g.run("input")                      # {"a": ..., "b": ..., "c": ...}
```

`add(name, node, *, deps=()) -> WorkflowGraph`, `await run(user_input, *,
thread_id="", run_id="", resolver=None) -> dict[str,str]`.

---

## 18. MCP — `mcp`

Connect Model Context Protocol servers and get their tools as `RemTool`s. Needs
the `mcp` extra.

```python
from remadk import connect_mcp
tools = connect_mcp({
    "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"]},
})
agent = Agent("worker", tools=tools)
```

`connect_mcp(servers: dict[str, dict]) -> list[RemTool]` — the `servers` map is
the `langchain-mcp-adapters` connection config.

---

## 19. Evaluation — `eval`

Declarative, dependency-free scoring of Master runs.

```python
from remadk import EvalCase, run_eval

cases = [
    EvalCase("answers", "scaffold an API", expect_substrings=["handled"]),
    EvalCase("delegates", "anything", expect_delegations=["worker"]),
    EvalCase("custom", "x", predicate=lambda res: res["text"].startswith("handled")),
]

def build_master(case: EvalCase) -> Master:     # fresh Master per case
    return Master("orchestrator", sub_agents=[Agent("worker")], model=...)

report = await run_eval(build_master, cases)
print(report.render())                          # table
report.ok(), report.pass_rate
```

`EvalCase(name, input, *, expect_substrings=(), expect_delegations=(),
predicate=None, thread_id="")`. `run_eval(factory, cases, *, checkpointer=None)
-> EvalReport`. A crashing/failing case is recorded with reasons, never aborts
the suite. `EvalReport`: `total`, `passed`, `failed`, `pass_rate`, `ok()`,
`render()`.

---

## 20. Recipes

**Master + two sub-agents, scoped delegation** (offline):

```python
import asyncio
from langchain_core.messages import AIMessage
from remadk import Agent, Master, run_master_result
from remadk.models.factory import make_fake_chat_model

def _call(name, args, cid):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": cid}])

researcher = Agent("researcher", mode="single_shot",
    model=make_fake_chat_model([_call("finish", {"summary": "sky scatters blue light"}, "r")]))
writer = Agent("writer", mode="single_shot",
    model=make_fake_chat_model([_call("finish", {"summary": "essay written"}, "w")]))
master = Master("orchestrator", sub_agents=[researcher, writer], max_steps=10,
    model=make_fake_chat_model([
        _call("delegate_to_researcher", {"task": "why is the sky blue"}, "d1"),
        _call("delegate_to_writer", {"task": "write an essay"}, "d2"),
        _call("finish", {"summary": "Research gathered and essay written."}, "f"),
    ]))

async def main():
    res = await run_master_result(master, "Explain why the sky is blue")
    print(res["text"])             # res["delegations"] holds each sub-agent's output
asyncio.run(main())
```

**Production wiring from config + storage:**

```python
from remadk import Master, run_master_result, make_storage
from remadk.config import load_config

cfg = load_config()                                  # REM_AI_* + remadk.toml
master = Master.from_config(cfg, name="orchestrator",
                            sub_agents=[Agent("researcher"), Agent("writer")])
res = await run_master_result(master, "Write the Q3 report")
```

**A sub-agent with sandboxed code execution** (see the RemTools reference):

```python
from remadk import Agent
from remtools import register_remtools
builder = Agent("builder")
register_remtools(builder, allow=["codeexec", "files"], sandbox="/work/project")
```

---

*Generated as the function-level companion to the conceptual
[`remadk-overview.md`](./remadk-overview.md). When a signature here disagrees
with the code, the code wins — file an update.*
