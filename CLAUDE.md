# CLAUDE.md

This file orients Claude Code (and any coding agent) in the **R.E.M. AI Core**
repo. The full guide lives in **[AGENTS.md](./AGENTS.md)** — read it first.

## What this repo is

Two `uv`-managed Python packages (Python ≥ 3.12), zero Django dependency:

- **[RemADK](./remadk)** — the agent framework (Master + sub-agents on LangGraph,
  scoped delegation, memory, skills, persistence, streaming/observability,
  scheduling, attachments/vision, pluggable storage, A2A, eval). Runs offline.
- **[RemTools](./remtools)** — optional, opt-in sandboxed toolkits (codeexec,
  docker, files, search, browser, ssh). Nothing wired by default.

## Documentation map (start here)

| Doc | Use for |
|-----|---------|
| **[AGENTS.md](./AGENTS.md)** | The repo guide — flow, conventions, layout, where things live. |
| **[remadk/docs/remadk-overview.md](./remadk/docs/remadk-overview.md)** | How the system fits together — architecture, run loop, concepts. |
| **[remadk/docs/remadk-reference.md](./remadk/docs/remadk-reference.md)** | Function-level API & usage for RemADK — every public call with signatures + examples. |
| **[remtools/docs/remtools-reference.md](./remtools/docs/remtools-reference.md)** | Function-level API & usage for RemTools + the sandbox safety model. |
| [remadk/docs/remadk-framework.md](./remadk/docs/remadk-framework.md) | Build history + per-step verification. |

To understand the **whole flow of RemADK + RemTools**, read AGENTS.md, then the
overview (concepts), then the reference docs (signatures), then
[`remadk/examples/`](./remadk/examples).

## Working here

```bash
cd remadk   && uv sync && uv run pytest                 # offline; no key/network
cd remtools && uv pip install -e . && uv run --extra dev pytest
```

Key invariants to preserve (details in [AGENTS.md](./AGENTS.md)):

- **Config-first** — subsystems read a typed `RemADKConfig`; only
  `remadk/config/sources.py` reads `os.environ` (precedence: object > file > env).
- **Single-root** — only a `Master` is a root; `run_master` enforces it.
- **Loop control lives in graph STATE, not `ToolContext`** (LangGraph copies the
  per-node config); the LangGraph surface is isolated to `remadk/agent/loop.py`.
- **Fail-open everywhere** — tool errors, missing extras, broken exporters,
  daemon jobs all degrade cleanly. Don't introduce crashes on those paths.
- **RemTools is opt-in and sandboxed** — don't wire it by default or loosen
  `SandboxFS`.
