# R.E.M. AI Core — Agent Guide

This repo is **R.E.M. AI Core**: two standalone, `uv`-managed Python packages
(Python ≥ 3.12) that together form a generic, batteries-included agent stack with
**zero Django dependency**.

| Package | What it is | Dir |
|---------|-----------|-----|
| **RemADK** | The agent framework — Master + sub-agents on LangGraph, scoped delegation, 3-layer memory, skills, persistence, streaming/observability, scheduling, attachments/vision, pluggable storage, A2A interop, eval. Runs **offline** with a bundled fake model. | [`remadk/`](./remadk) |
| **RemTools** | Optional, **opt-in** heavy/abusable toolkits (code exec, Docker, files, search, browser, SSH) — sandboxed, nothing wired by default. | [`remtools/`](./remtools) |

RemTools depends on RemADK. Build agents with RemADK; bolt on RemTools per agent
only when you need execution/IO power.

---

## Read these first (the whole flow)

Documentation is layered — pick by what you need:

| Doc | Read it for |
|-----|-------------|
| **[remadk/docs/remadk-overview.md](./remadk/docs/remadk-overview.md)** | **How the pieces fit** — architecture diagram, the run loop, core concepts, design decisions. Start here to understand the system. |
| **[remadk/docs/remadk-reference.md](./remadk/docs/remadk-reference.md)** | **Function-level API & usage** — every public class/function/tool with exact signatures, defaults, and runnable examples. Use this to actually call things. |
| **[remtools/docs/remtools-reference.md](./remtools/docs/remtools-reference.md)** | **RemTools API & usage** — the opt-in toolkits, the sandbox safety model, per-toolkit signatures. |
| [remadk/docs/remadk-framework.md](./remadk/docs/remadk-framework.md) | Build history + per-step verification (what was proven and how). |
| [remadk/README.md](./remadk/README.md) · [remtools/README.md](./remtools/README.md) | Quickstart + subsystem map per package. |

**Suggested path:** overview (concepts) → reference (signatures) → the runnable
examples in [`remadk/examples/`](./remadk/examples).

---

## The flow in 30 seconds

```
Caller (CLI / cron / host app)
   │  run_master / run_master_result / run_batch   (single-root invariant)
   ▼
Master (the only root)
   │  LangGraph loop:  agent node ⇄ tools node
   │  model picks a tool → tools node runs it vs ToolContext → loop or END
   ▼
delegate_to_<name> → Sub-agent (Agent or RemoteAgent), own fresh ToolContext
                     (no master-history bleed)

Cross-cutting, all pluggable: config · memory(short/long/episodic+learning) ·
skills · persistence/compaction · storage · streaming/observability/metrics/activity

Opt-in per agent: RemTools (codeexec / docker / files / search / browser / ssh), sandboxed
A peer direction: any Master can be exposed as — or consume — an A2A agent
```

- **`Agent`** = one LLM worker (tools, model level, loop). Cannot be a root.
- **`Master`** = an `Agent` that orchestrates sub-agents. The **only** root.
- **`ToolContext`** = per-run state handed to every tool.
- **Delegation** = `delegate_to_<name>`, scoped (zero history bleed; local or remote A2A).
- **Loop modes** = `loop` (default, hard-capped) / `single_shot` (one turn, no loop-back).

Full detail: [remadk-overview.md §3 "How a run works"](./remadk/docs/remadk-overview.md).

---

## Minimal usage

```python
import asyncio
from remadk import Agent, Master, run_master_result
from remadk.config import load_config

master = Master.from_config(load_config(), name="orchestrator",
                            sub_agents=[Agent("researcher"), Agent("writer")])
res = asyncio.run(run_master_result(master, "Explain why the sky is blue"))
print(res["text"])
```

Add execution power to a sub-agent:

```python
from remtools import register_remtools
register_remtools(Agent("builder"), allow=["codeexec", "files"], sandbox="/work/project")
```

No API key? Pass `model=make_fake_chat_model([...])`
(`remadk.models.factory`) — every example/test runs offline this way.

---

## Working in this repo

```bash
# RemADK
cd remadk && uv sync && uv run pytest          # offline; no key/network
uv sync --extra openai                          # + a real provider client
uv run python examples/master_with_subagents.py

# RemTools
cd remtools && uv pip install -e . && uv run --extra dev pytest
```

Conventions and gotchas (from the build notes):

- **Config-first.** Every subsystem reads a typed `RemADKConfig`. Only
  `remadk/config/sources.py` touches `os.environ`. Precedence: **object > file
  (`remadk.toml`) > env (`REM_AI_*`)**.
- **One credential path.** `REM_AI_API_KEY` + `REM_AI_BASE_URL` cover OpenRouter
  / Ollama / vLLM / TGI via the openai-compatible engine; optional
  `REM_AI_MODEL_HIGH/MID/LOW` tier split.
- **Loop control lives in graph STATE, not `ToolContext`** — LangGraph copies the
  per-node `config` (which carries `ctx`), so `finish`/`ask_user`/delegation
  signals are mirrored into state inside the `tools` node. If you touch
  `remadk/agent/loop.py`, keep that invariant. LangGraph version churn is
  isolated to that one file.
- **Fail-open everywhere.** Tool errors, broken OTLP exporters, missing-extra
  backends, skill distillation, daemon jobs — all degrade to a clean
  observation/no-op, never a crash. Preserve this when extending.
- **Opt-in danger.** RemTools is never wired by default; file/exec/search
  toolkits are sandbox-confined (`SandboxFS` refuses every path escape). Don't
  loosen the sandbox.
- **Two top-level package dirs** (`remadk/`, `remtools/`) are intentional —
  reusable framework packages.

---

## Where things live

```
remadk/remadk/
  agent/        Agent, Master, Supervisor, planner, delegation, loop, result
  tools/        @tool, RemTool, ToolContext, ToolResult, registry, builtin/
  config/       RemADKConfig + loader (object > file > env)
  models/       resolver (REM_AI_*), factory (real + fake chat models)
  memory/       short / long / episodic + learning loop
  skills/       registry + agentskills.io interop + autogen
  persistence/  make_checkpointer   ·  compaction/ HistoryCompactor
  streaming/    EventStream         ·  activity/ ActivityLog  ·  observability/ tracer
  schedule/     CronScheduler       ·  daemon/ BackgroundDaemon (default OFF)
  attachments/  ingestion · vision · imagegen (config-gated)
  storage/      StorageProvider · LocalStorage · CompositeStorage · pg/vector/redis
  a2a/          server · client/RemoteAgent · card · asgi · task
  eval/         EvalCase · run_eval · EvalReport
  workflow/     Chain · WorkflowGraph    ·  mcp/ connect_mcp
  runner.py     run_master · run_master_result · run_batch
remtools/remtools/
  _sandbox.py   SandboxFS (escape-proof) · SandboxCodeExec (no-fail)
  codeexec/ docker_runner/ files/ search/ browser/ ssh/
```

For exact signatures of anything above, go to
[remadk-reference.md](./remadk/docs/remadk-reference.md) /
[remtools-reference.md](./remtools/docs/remtools-reference.md).
