# RemADK

A generic, batteries-included agent framework built **on LangGraph**, with **zero
Django dependency**. Master + sub-agents, scoped delegation, 3-layer memory,
skills, durable persistence, streaming/observability, cron/daemon, attachments &
vision, pluggable storage, A2A interop — all runnable offline with a bundled fake
chat model.

## Install

```bash
cd remadk
uv sync                      # core
uv sync --extra openai       # + a provider client (or anthropic / google / groq)
```

Optional extras: `postgres`, `vector`, `redis`, `chroma` (storage), `otlp`
(tracing export), `attachments`, `mcp`, `supervisor`, `a2a` (HTTP transport).

## Quickstart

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

No API key handy? Pass `model=` a fake scripted model — see `examples/`.

## Configuration

One typed `RemADKConfig` (Pydantic v2), resolved with precedence **object > file
(`remadk.toml`/`.yaml`) > env (`REM_AI_*`)**. No subsystem reads `os.environ`
directly. Generic credentials (`REM_AI_API_KEY` + `REM_AI_BASE_URL`) ride one
openai-compatible path, so OpenRouter / Ollama / vLLM / TGI all work with one key;
optional `model_high`/`model_mid`/`model_low` gives a cheap/strong tier split.

## What's inside

| Area | Module | Highlights |
|------|--------|-----------|
| Agents | `agent/` | Master single-root invariant, scoped delegation (no history bleed), loop/single_shot modes |
| Memory | `memory/` | short / long / episodic + retrieve-before / write-after learning loop |
| Skills | `skills/` | registry + agentskills.io import/export + auto-generation |
| Persistence | `persistence/`, `compaction/` | durable resume by `thread_id`, history compaction |
| Observability | `observability/`, `metrics/`, `streaming/`, `activity/` | fail-open span tree, OTLP, usage analytics, seq events + replay |
| Scheduling | `schedule/`, `daemon/`, `runner.py` | cron, background daemon (default OFF), parallel batch runner |
| Multimodal | `attachments/` | ingestion + chunking, config-gated vision/image |
| Storage | `storage/` | one `StorageProvider` protocol; local default; postgres/qdrant/redis swap-in |
| A2A | `a2a/` | expose a Master as a peer (card + server + task lifecycle); consume a peer as a sub-agent |
| Eval | `eval/` | declarative `EvalCase` scoring of Master runs |

## Examples

```bash
uv run python examples/master_with_subagents.py   # Master + 2 sub-agents, scoped delegation
uv run python examples/a2a_peer_demo.py           # delegate to a remote A2A peer
uv run python examples/eval_suite.py              # score a Master against declarative cases
uv run python examples/remtools_optin.py          # sandboxed exec/files (needs remtools)
```

## Test

```bash
uv run pytest          # offline; no API key / network needed
```

## Optional: RemTools

Heavy/abusable capabilities (code execution, Docker, files, browser, SSH) live in
the sibling **RemTools** package and are opt-in per agent. See `../remtools`.
