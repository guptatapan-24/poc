# Changelog

## 0.3.0 (unreleased)

### Added: workspace and sandbox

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
