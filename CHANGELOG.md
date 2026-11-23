# Changelog

## 0.3.1 (2026-11-23)

Seven small gaps a code team found while moving onto 0.3.0. Additive: 0.3.0 specs and code keep working; the one
behaviour change is that a swarm's coordinator no longer gets the whole context by default (gap 17).

### Added

- **Per-role sandbox in a swarm** (gap 15): `Swarm(sandbox=team_sandbox)` and `Role(sandbox="writable" | "readonly" |
  "none" | <sandbox>)`; default: writable for the worker, read-only for every other role. Each role gets an
  `adk.sandbox.SandboxView` of the one sandbox; views share a `ModeGate`, so commands of one mode run side by side and
  a mode change never happens under a running command. `Role(agent_options={...})` for one role's `Agent(...)`
  keywords; `Swarm.close()` stops the team's sandbox. Without `sandbox=` nothing changes.
- **Context routing in a swarm** (gap 17): `Swarm(context_roles=[...], plan_context=fn)`. Default: the context goes
  to the worker, the researchers and the reviewer in review mode; the coordinator gets only the `brief`, or
  `plan_context(request, context)`'s short summary. Saves the coordinator ~1.5-2k tokens per run.
- **`[endpoint]` model options** (gap 18): `temperature`, `timeout`, `max_retries`, and `options` per tier or model
  name (`[endpoint.options.high] timeout = 300`), applied to the model client. Unset: as in 0.3.0.
- **`[exec_output]`** (gap 22): `execute` output shaped before the model sees it: `head`, `tail`, `failure_lines`
  matching `failure_pattern`, `max_chars`, `line_chars`. The exit code is always kept; the `exec.*` events keep the real
  output. Per role through `Role(spec={"exec_output": {...}})`. Off unless set.
- Sandboxes name their working directory: `workdir` (docker `/workspace`, http the remote workspace), an optional
  protocol member.

### Fixed

- **`[surface] writable` and `execute`** (gap 16): `execute` is no longer refused on a read-only sandbox (its
  `readonly` flag, `[sandbox] read_only`, a read-only view); `sandbox:exec` decides. On a writable sandbox it is still
  refused, since a shell writes anywhere.
- **Token parts** (gap 19): nested or overlapping context tags (`<context>` around `<context-pack>`) are counted once;
  the parts always sum to the billed input and none is negative (property-tested). Billed input with nothing to share it
  by goes to `history` instead of being dropped.
- **Sandbox note** (gap 21): the system-prompt note names only the tools the agent has. No file-tool path mapping for a
  role without file tools, no note about commands for a role without `execute`, and the real working directory
  (`/workspace` for docker) with "there is no `/src` folder in the sandbox".

### Not done

- Gap 20 (extra docker bind mounts, an engine-start hook) stays product-specific: a subclass of `DockerSandbox`
  overriding `protected_mounts` / `ensure` remains the way.

## 0.3.0 (2026-11-23)

A run explains itself, and a product gets a team with an honest verdict loop. Everything is additive: 0.2.0 specs,
code and HTTP calls keep working unchanged.

### Added

- **Run trace** (`adk.trace`, [docs/trace.md](docs/trace.md)): every run records a tree of steps with no product code:
  the run, plan first, every model call (tokens in / out / cached, input tokens by part), every tool call (full redacted
  arguments, result, files written), every refused call, and how it ended. `agent.trace(run_id)`, saved at
  `<state_dir>/runs/<id>.trace.json`. A host records many runs into one trace: `run(..., trace=, trace_step=,
  trace_role=)`. Versioned schema (`adk.trace`, version 1) with a JSON Schema file
  (`src/adk/trace/trace.schema.json`); traces of the first format are read too.
- **HTML report**: `adk.trace.render_html(trace)`, one standalone page (flow chart, summary, details on click),
  offline and byte-identical for the same trace.
- **Swarm** (`adk.swarm`, [docs/swarm.md](docs/swarm.md)): coordinator, worker(s), the product's checks, tester and
  reviewer in parallel with fresh contexts, verdicts (a missing one fails), only the findings and the current diff
  looped back to the worker, `max_rounds`, never "done" when a verdict or a check failed. Research and review variants.
  Each role is its own `Agent` with its own deny list and lean surface; every step is in the trace.
- **`[surface]`**: `offered` (allow-list of tools, deepagents' built-ins included), `builtin_prompt = false` (the
  agent's prompt alone), `writable` path patterns, `write_tools`, `descriptions`.
- **`[endpoint]`**: per-agent model endpoint from env var names (`base_url_env`, `api_key_env`, `tiers`).
- **Per run**: `deny=[...]` narrows one run (event reason `run_denied:...`), `sinks=[...]` and `middleware=[...]` for
  one run only, `secrets=[...]` masked from then on.
- **Events**: `model.text` (what the model said; streamed `delta` pieces when the provider streams; text only with
  capture `full` or `telemetry.model_text = true`); `tool.denied` for every refused call, and `on_tool_denied(ctx,
  tool, args, reason)` on extension middleware; `model.call` has `parts`, and cache hits are read from the raw usage of
  OpenAI-compatible providers too.
- **Approvals** carry the full arguments, redacted (`Approval.args`), beside the 300-character preview.
- Built-in `delete` is mapped to `fs:write` under a permission map (it was refused as undeclared).

### Engine gaps from the proof of concept

| Gap | Closed by |
|---|---|
| 1 filesystem on disk, 3 sandboxed execution | Not here: a separate branch (`feat/sandbox`) |
| 2 remove built-in tools | `[surface] offered` |
| 4 per-agent model URL / key | `[endpoint]` |
| 5 per-run permissions | `run(..., deny=[...])` |
| 6 tool started, streamed model text | `tool.start` (0.2.0), `model.text` |
| 7 full approval arguments | `Approval.args` |
| 8 extra secret values | `adk.redaction.add_values` (0.2.0), and `run(..., secrets=[...])` |
| 9 replace a built-in by name | Dropped: take the built-in away with `offered` and add your tool under another name |
| 10 lean mode | `[surface] offered` + `builtin_prompt = false` |
| 11 token parts | `model.call` `parts`, trace `parts`, `CONTEXT_TAGS`; cache hits from raw usage |
| 12 per-run sinks / middleware | `run(..., sinks=, middleware=, trace=)` |
| 13 refusals invisible to extensions | `tool.denied` event, `on_tool_denied` hook, `denied` trace steps |
| 14 orchestration primitive | `adk.swarm` |

### Added: workspace and sandbox (gaps 1, 3)

Everything is additive: without `workspace` or a sandbox an agent behaves exactly as in 0.2.0.

- **Workspace** ([docs/workspace.md](docs/workspace.md)): `workspace = "dir"` (or `[workspace]` with `read_only`,
  `protect`, `max_file_bytes`), also `Agent(workspace=...)`. The built-in file tools work on that folder through virtual
  paths. Every path is checked: no `..`, `~`, NUL or drive letter; a symlink or Windows junction / reparse point on any
  component is refused and left out of `ls`, `glob` and `grep`; the resolved path stays inside; size caps; `protect`
  (default `.git`) and `read_only` are never written. What deepagents offloads stays in state under `/.adk_scratch/`.
  `adk.workspace` exposes the checks (`check`, `read_bytes`, `write_bytes`, `list_dir`, `WorkspaceBackend`).
- **Sandbox** ([docs/sandbox.md](docs/sandbox.md)): the `adk.sandbox.Sandbox` protocol (`ensure`, `exec` with timeout,
  streamed output and exit code, `read_file` / `write_file` / `list_files`, `readonly`, `network`, `close`), adapted to
  deepagents' `SandboxBackendProtocol`, so deepagents' own `execute` tool runs in the agent's sandbox. `execute` needs
  `sandbox:exec`; `sandbox_network` (backends that allow it) needs `net:allow` and always a person's yes. Set it with
  `Agent(sandbox=...)` or `[sandbox]`; `Agent.close()` stops it.
- Two backends: `DockerSandbox` (cap-drop ALL, no-new-privileges, `--init`, memory / CPU / pids caps, network off,
  workspace bind mount, optional read-only, protected paths mounted read-only, timeout killed inside the container,
  per-name container replacing only its own, a cap on concurrent sandboxes, image pulled never built) and `HttpSandbox`
  (a central sandbox service: lease, NDJSON exec, kill, touch, stop, file API, client key from an env var and optional
  act-as).
- Telemetry: `exec.start`, `exec.output` (redacted, at most one a second), `exec.end` (exit code, duration, status).

## 0.2.0 (2026-11-21)

ADK becomes the one agent engine a product builds on, instead of a product forking generic agent code. The audit
behind this release is [docs/vc-engine-gap.md](docs/vc-engine-gap.md). Everything is additive: 0.1.0 specs, code and
HTTP calls keep working unchanged.

### Fixed

- A `memory` entry mounted its file's whole folder, so an agent could read what sat beside it, such as a `.env`. Each
  memory file is now copied alone into a folder of its own under `<state_dir>/mounts/` and only that is mounted,
  refreshed every turn. A missing memory file is a `ConfigError`.

### Added

- **Plan first** (`[plan]`): one cheap model call writes a plan; the engine (`approval = "auto"`) or a person
  (`"person"`) approves it through the approval API (approval id `plan`): as it is, edited (`approve(..., plan=[...])`),
  after a revision (`decision="revise"`, `note=...`), or rejects it. The work starts from a fresh context holding the
  request, the approved plan and the run's `brief` (`fresh_context`, on by default). A question needs no plan; a failed
  plan call falls back to a plan made from the request. `RunRecord` gains `planning`, `plan`, `brief`, `meta`,
  `graph_thread`; `adk.Plan` is exported.
- **Extension hook**: `Agent(middleware=[...])` takes a product's own middleware (instances, or `factory(ctx, main)`),
  run inside ADK's stack; `run(..., meta={...})` labels a run for it; `run(..., plan=..., brief=...)` per run.
- **Pitfalls**: `pitfalls = ["file.md"]` and `Agent(pitfalls_from=fn)` add known pitfalls to the main agent's prompt,
  capped at 8 items.
- **Parallel cap**: `limits.max_parallel_tasks` caps the sub-agent `task` calls started from one model reply.
- **Approvals**: `@needs_approval` (and tool metadata `needs_confirmation`) gates a tool without a spec entry; the answer
  `always` approves the tool for the rest of the thread, for that principal only (event `approval.remembered`).
  Permissions are still enforced.
- **Thread ownership**: a thread is recorded to the principal that used it first (`<state_dir>/threads.json`); another
  principal starting a run on it gets `ThreadForbidden`, HTTP 403 (was a 409 based on earlier run records only).
- **Limits**: `soft_seconds`, a soft time budget the agent is told about (event `limit.soft`); `retry_backoff_max_seconds`
  (was a fixed 60).
- **Inbox**: steering messages ask for a one-line acknowledgement; blank ones are skipped; a message that arrives after
  the turn's last model call starts one more turn instead of being dropped.
- **Self-heal**: a tool's exception gets a hint by its kind (arguments, timeout, not found, not allowed).
- **Redaction**: `adk.redaction.add_patterns` and `add_values` for a host's own token shapes and secret values.
- **Telemetry**: `tool.start`, `todo`, `task.capped`, `plan.*`, `pitfalls.failed`; `context.trim` reports
  `tokens_saved`; `tool.call` carries the output (40,000 characters) with `capture = "full"`; `model.call` has
  `purpose: "plan"` for the planning call.
- HTTP: `POST /runs` accepts `plan`, `brief`, `meta`; `POST /runs/{id}/approve` accepts `plan` (edited steps) and the
  decisions `always` and `revise`.

## 0.1.0

The first release: one-file agents on deepagents with limits, telemetry, authn/authz, approvals, checkpoints and a
progress watchdog.
