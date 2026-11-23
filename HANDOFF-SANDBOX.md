# HANDOFF: workspace and sandbox (feat/sandbox)

Branch `feat/sandbox`, from `feat/vc-generic` (ADK 0.2.0, 8b828c3). Not pushed. To be merged with `feat/swarm` for
0.3.0. Closes gaps 1 and 3 of the code agent POC (its README, "ADK gaps found").

## Commits

- `b6b4f34` feat: workspace folder and sandboxed execution (code + tests)
- `60136f1` docs: workspace and sandbox (spec, api, telemetry, changelog 0.3.0)
- `8fc0dc2` docs: HANDOFF-SANDBOX.md
- `dfdfc71` fix(security): protected paths compared as the filesystem compares names (review finding,
  MEDIUM: `.GIT/config`, `.git./config`, `.git /x`, `GIT~1` bypassed `protect` on Windows/macOS)
- this update of the file: the commit after those

## POC gap -> ADK API

| POC gap | POC workaround | ADK API now |
|---|---|---|
| 1. No filesystem on disk for the agent | wraps private `adk.compile._backend` to put a `FilesystemBackend` under the routes (`src/rca/agent.py`); host reads through `src/rca/safefs.py` | `workspace = "dir"` / `[workspace] path, read_only, protect, max_file_bytes`, `Agent(workspace=...)`. The file tools work on the folder through `adk.workspace.WorkspaceBackend`: no `..`/`~`/NUL/drive letter, symlinks and junctions refused on every component and left out of ls/glob/grep, inside-check, size caps, `protect` (default `.git`) never written. Host code: `adk.workspace.check / read_bytes / write_bytes / list_dir`. Offloads under `/.adk_scratch/` in state. |
| 3. No sandboxed execution | own `run` tool + `DockerSandbox` / `RchSandbox` (`src/rca/sandbox.py`, `tools.py`) | `adk.sandbox.Sandbox` protocol; `Agent(sandbox=...)` or `[sandbox] backend = "docker" \| "http"`. deepagents' own `execute` tool runs there (adapter to `SandboxBackendProtocol`), permission `sandbox:exec` (approvals apply: `approvals = ["sandbox:exec"]`); `sandbox_network` tool = `net:allow` + always a yes (docker only). `DockerSandbox` = the POC's hardened argv generalised (image a parameter, `protect` paths mounted read-only instead of the git-dir special case, named `volumes` with host-side mount points, cap on concurrent containers, vanished container -> 125). `HttpSandbox` = lease/exec/kill/touch/stop + file API of a central sandbox service, key from `key_env`, optional act-as. Events `exec.start/output/end`. `Agent.close()`. |

What the POC can drop when it moves to this: the `_compile._backend` patch (use `workspace`), `safefs.py` (use
`adk.workspace`), its `run` tool and both sandbox classes (use `execute` + `DockerSandbox` / `HttpSandbox`), and its
`shell:run` permission (use `sandbox:exec`). It keeps `hostgit.py`: commits and pushes on the host are a product
concern, and `protect = [".git"]` already keeps the sandbox from writing the git dir. A POC whose git dir lives
outside the tree mounts it with its own `DockerConfig`-style setup or keeps its subclass.

## API (new, all additive)

```python
from adk import Agent
from adk.sandbox import DockerSandbox, DockerConfig, HttpSandbox, Sandbox, ExecResult, SandboxError, SandboxRefused
from adk.workspace import WorkspaceBackend, PathRefused, check, read_bytes, write_bytes, list_dir

Agent(..., workspace="work", sandbox=DockerSandbox("name", "work", DockerConfig(image="python:3.12-slim")),
      permissions=["sandbox:exec"])
agent.sandbox; agent.workspace; agent.close()
```

Spec: `workspace` (str or table), `[sandbox]` (see docs/spec.md). Docs: docs/workspace.md, docs/sandbox.md, rows in
docs/spec.md, docs/api.md, docs/telemetry.md, README links, CHANGELOG 0.3.0 section "Added: workspace and sandbox".

## Merge notes for feat/swarm

* `src/adk/compile.py`: two lines in `build_graph`, right after the `_backend(...)` call (`workspace_backend(ctx,
  backend, base_dir)` and the prompt line), plus one import. swarm changes the `main_model` line just above and adds
  `lean_prompt` below: no overlapping lines. `lean_prompt` then includes the sandbox note, which is wanted.
* `_backend` itself is untouched (swarm took its own workspace version out again in 4bb4569).
* `src/adk/spec.py`: `WorkspaceSpec` / `SandboxSpec` go right before `class AgentSpec`; two fields, a private attr and
  a validator at the end of `AgentSpec`. swarm's `SurfaceSpec` / `Endpoint` sit after `PlanSpec`: separate places.
* `src/adk/agent.py`: a `sandbox=` keyword in `__init__`, setup after `base_dir`, `_registry` and `close()` after
  `attach`. swarm changes `run` / `arun` / `trace`: separate places.
* `authz.BUILTIN_TOOLS`: unchanged here (swarm adds `delete`). With a sandbox, `execute` is registered as a tool
  requiring `sandbox:exec` instead of the built-in `shell:execute` mapping.
* swarm's `[surface] offered` lists `execute` among the built-ins: an agent with a sandbox and an `offered` list must
  name `execute` (and `sandbox_network`) to keep them.
* Docs: README "More" list, docs/api.md, docs/telemetry.md (one row) and CHANGELOG may need a trivial hand merge.
* Not touched: middleware stack ordering, runner, runner events, trace.

## Tests

`tests/test_workspace.py` (path rules, symlink, Windows junction, caps, protect, read-only, agent end to end),
`tests/test_sandbox.py` (protocol, docker argv and lifecycle with a fake CLI, HTTP contract against a fake service on
a real socket, permissions, approvals, network tool, telemetry and redaction, remote files, spec),
`tests/test_sandbox_docker.py` (marker `docker`: one real container, `alpine:3.20` or `ADK_TEST_DOCKER_IMAGE`, only
when the engine answers and the image is already pulled; 512m, 64 pids; removed after).

`uv run pytest -q`: 306 passed, 1 skipped (postgres) in 169 s, one process, the docker test included and run for
real on the local engine (alpine:3.20, container removed). `git merge-tree feat/swarm feat/sandbox` (2026-11-23):
only CHANGELOG.md conflicts (both add a 0.3.0 heading; keep both sections); code files auto-merge.
`tests/test_running.py::test_an_alive_agent_repeating_itself_is_not_progress` takes 64-70 s alone on this PC (same
on feat/vc-generic) and hit the 90 s timeout once while another suite ran in parallel: timing, not this branch.

## Not done

* No real call against a live central sandbox service: the HTTP backend is tested against a fake of the documented
  contract only.
* Ports, previews, tunnels, egress allow-lists and tar transfers of the service are not in the protocol.
* `read_only` on the HTTP backend only refuses writes through the file API; commands can still write (the service
  decides mounts). Pair it with `deny = ["fs:write"]`.
* With `RemoteFiles` (sandbox, no workspace), `grep`/`glob` run deepagents' fixed scripts as commands in the sandbox
  under the file permissions (`fs:read`), not `sandbox:exec`; they need `python3` in the image.
* The POC itself is not migrated to the new API (read-only for this task).

## Security fix dfdfc71 (protected-path aliases)

* `adk.workspace.canon`: per component, trailing dots and spaces dropped and case folded on Windows and macOS;
  `protected()` compares components in that form on both sides (globs on the canonical relative path).
* With the workspace root known, the target's realpath (deepest existing ancestor; expands 8.3 names such as `GIT~1`)
  is compared with each existing protected entry's realpath.
* A `.git` component is never written, whatever `protect` says, unless `allow_git` (new `[workspace] allow_git`,
  `WorkspaceBackend(allow_git=)`, `DockerConfig(allow_git=)`).
* `:` in a name (alternate data streams), reserved device names (`CON`, `NUL`, `COM1`...`LPT9`, any extension) and
  dot/space-only names are refused outright, reads included.
* `DockerSandbox.protected_mounts` mounts each entry by its real on-disk name (`.GIT` stays `.GIT`), `.git` included
  even with an empty `protect`.
* Tests (Windows): `.GIT/config`, `.Git/hooks/...`, `.git./config`, `.git /x`, `.git. ./x`, `.GIT`, the real 8.3 short
  name of `.git` (read from `dir /x`), case-insensitive `protect` entries and globs, `a.txt:evil`, `src/a.py:$DATA`,
  `CON`, `nul.txt`, `COM1`, `LPT9.log`, `aux `, `. .`, `...`, docker mounts and writes by alias; ordinary names
  (`.gitignore`, `.github/`, `console.py`, `README.MD`) still work. Full suite: 327 passed, 1 skipped.
