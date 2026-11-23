# Public API

Everything here is what a host may rely on. `adk.*` names not listed here are internal and can change. The version is
`adk.__version__`; breaking anything on this page means a new major version once 1.0 is reached.

## Installing in a host

ADK is a wheel with no dependency on any host product. `uv build` makes `dist/adk-*.whl`. Add the
`postgres` extra for Postgres checkpoints. Install from your own index or the file: this project does not claim the name
on public package indexes, so a bare `pip install adk` may fetch something else.

## Python

```python
from adk import Agent, AgentSpec, Identity, PermissionMap, PolicyDecider, Decision, Principal, requires, needs_approval
```

### `Agent`

```python
Agent(spec=None, *, tools=(), model=None, models=None, permission_map=None, decider=None, sinks=(), on_pause=None,
      state_dir=None, base_dir=None, http=None, middleware=(), pitfalls_from=None, **fields)
Agent.from_file(path, **same_keywords)
```

| Argument | Meaning |
|---|---|
| `spec` / `**fields` | An `AgentSpec`, a dict, or the fields as keywords. Only `name` and `prompt` are required. |
| `tools` | Functions or LangChain tools. |
| `model`, `models` | A model object for the agent; `{spec string: object}` for tiers or sub-agents. |
| `permission_map` | A `PermissionMap`; overrides `[permission_map]` in the spec. |
| `decider` | A `PolicyDecider`. |
| `sinks` | `TelemetrySink`s, on top of the built-in ones. |
| `on_pause` | `fn(run: RunRecord, reason: str)`: a run needs a person. Exceptions are logged. |
| `state_dir` | Run records, events, default checkpoints. Default `.adk/<name>` (beside the file for `from_file`). |
| `base_dir` | Relative paths in the spec resolve here. |
| `http` | An `httpx.AsyncClient` for issuer calls. |
| `middleware` | A product's own middleware: `AgentMiddleware` instances (main agent only) or `factory(ctx, main)` callables (main agent and sub-agents, every turn). They run inside ADK's stack. Since 0.2.0. |
| `pitfalls_from` | `fn(run) -> list[str]`: known pitfalls added to the main agent's prompt every turn. Since 0.2.0. |
| `sandbox` | An `adk.sandbox` backend (`DockerSandbox`, `HttpSandbox`) or any object with the `Sandbox` protocol: deepagents' `execute` tool runs there. Overrides `[sandbox]`. See [sandbox.md](sandbox.md). Since 0.3.0. |

Construction raises `ConfigError` with a plain message if the spec is invalid, or if auth is `none` under
`ADK_ENV=production`.

| Method | Does |
|---|---|
| `run(text, *, user=None, thread_id=None, continuous=None, brief=None, plan=None, meta=None) -> RunRecord` | Blocks until the run ends or needs someone. `plan` overrides `plan.enabled` for this run, `brief` is background for the plan and the work, `meta` the host's labels. |
| `arun(...)` | The same, from async code. Use this inside an event loop. |
| run options (both) | `trace=`, `trace_step=`, `trace_role=`: record into a host's `adk.trace.Trace` ([trace.md](trace.md)). `sinks=[...]`, `middleware=[...]`: telemetry sinks and extension middleware for this run only, so one agent object serves many runs. `secrets=[...]`: values masked everywhere from now on. `deny=[...]`: tool names or permission patterns refused for this run only; it narrows, never widens |
| `trace(run_id)` | The run's own trace (`adk.trace.Trace`), or `None` when it recorded into a host's trace. Saved at `<state_dir>/runs/<id>.trace.json` |
| `approve(run_id, approval_id, decision="approve", *, by=None, note=None, plan=None)`, `aapprove` | Answers an approval and continues. A tool call: `approve`, `always` (no more questions for that tool on that thread) or `reject`. The plan (`approval_id="plan"`): `approve` (`plan` = edited steps), `revise` (`note` = the change) or `reject`. |
| `resume(run_id, *, user=None)`, `aresume` | From a pause or a crash, from the checkpoint. A token for the same person renews their proof. |
| `cancel(run_id)` | Stops one run. |
| `await acancel(run_id, reason)` | The same, from async code. |
| `get(run_id)`, `events(run_id)` | The record, and its events. |
| `revoke(identity_id)`, `restore(identity_id)` | That identity is gone or back. Runs involving it pause at the next step. Survives restarts. |
| `kill(reason)`, `revive()` | Stops all runs and refuses new ones, across restarts, until revived. |
| `capabilities(principal=None)` | Async. Tools, skills, MCP, required and granted permissions. |
| `serve(host="127.0.0.1", port=8000, **uvicorn_options)` | Serves the HTTP API and the schedule. |

`user` is a bearer token. `None` means an autonomous run of this process. With auth `none`, an `Identity` is accepted too.

A run's `stop_reason` is plain text, and its status is one of `running`, `idle`, `waiting_approval`, `paused`, `done`,
`stopped`, `cancelled`, `failed`.

### `RunRecord`

`id, thread_id, agent, input, trigger, continuous, status, stop_reason, output, principal, turns, steps, tokens_in,
tokens_out, spend_usd, active_seconds, failures, goal_summary, next_turn_at, approvals, created_at, updated_at`, and since
0.2.0 `planning, plan, meta, graph_thread` (`brief` is kept but not shown).
Each of `approvals`: `id, interrupt_id, tool, args_preview, permissions, decision, by, note`. An `always` answer is kept per thread
and per principal (the human, else the agent; `local` with auth `none`): it never applies to anyone else on that thread.
A thread belongs to the principal that used it first; another principal starting a run on it gets `ThreadForbidden`
(HTTP 403). A plan waiting for a person
is one entry with `id = "plan"`, `tool = "plan"` and an empty `interrupt_id`.
`plan`: `title, steps, risks, status` (`proposed`, `approved`, `rejected`), `source` (`model`, `fallback`, `edited`),
`revisions, by`.

### Extending

```python
from langchain.agents.middleware import AgentMiddleware

class TurnKind(AgentMiddleware):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx                       # adk.context.RunContext: spec, run, telemetry, authorizer

    async def awrap_model_call(self, request, handler):
        kind = self.ctx.run.meta.get("kind", "build")
        return await handler(request.override(system_prompt=f"{request.system_prompt}\nThis turn is a {kind}."))

agent = Agent(name="product", prompt="...", middleware=[lambda ctx, main: TurnKind(ctx) if main else None])
agent.run("hi", meta={"kind": "chat"}, plan=False)
```

Order: ADK's stack (limits, inbox, context guard, redaction, permissions, parallel cap, approvals, tool telemetry,
self-heal) is outermost, the host's middleware innermost. A host's tools are enforced like any other: with a permission
map, declare them in `permission_map.tools`.

`adk.redaction.add_patterns(patterns)` and `add_values(values)` add a host's token shapes and exact secret values to
every redaction, process-wide.

### `PolicyDecider`, stable

```python
class PolicyDecider(Protocol):
    async def decide(self, principal: Principal, permission: str, tool: str | None) -> Decision: ...

class Decision:   allow: bool; reason: str; subject: str | None = None; pause: bool = False
class Principal:  agent: Identity; human: Identity | None; holder: Identity | None; delegation: str
class Identity:   id: str; roles: list[str]; permissions: list[str]; denied: list[str]; expires_at: float | None
```

- `decide` is called once for each permission of each tool call that the agent's own permissions allow, and once at the
  start of every turn with `permission="agent:run"` and `tool=None`.
- With a decider, the host answers for the human and the holder. The agent's permissions from the spec stay local: a
  host cannot widen them, and is not even asked if the agent lacks the permission. Explicit `denied` lists still win.
- `pause=True` pauses the run and calls `on_pause`: use it for "holder removed". `allow=False` alone at the start of a
  turn cancels the run; on a tool call it denies that call and the agent goes on.
- An exception counts as a denial, with reason `decider_error:<type>`. A broken policy service fails closed.

### `TelemetrySink`, stable

```python
class TelemetrySink(Protocol):
    def emit(self, event: dict) -> None: ...
```

See [telemetry.md](telemetry.md). A sink that raises is logged and ignored. Keep it fast; it runs on the agent's loop.

### `requires`, `PermissionMap`

See [auth.md](auth.md).

### Workspace and sandbox, since 0.3.0

`workspace` is a spec field (`Agent(workspace="dir")`): see [workspace.md](workspace.md). `Agent.close()` stops the
agent's sandbox; `agent.sandbox` is it. Stable: the `adk.sandbox.Sandbox` protocol, `ExecResult`, `SandboxError`,
`SandboxRefused`, `DockerSandbox` / `DockerConfig`, `HttpSandbox`, and in `adk.workspace` `check`, `read_bytes`,
`write_bytes`, `list_dir`, `PathRefused`, `WorkspaceBackend`. The adapters in `adk.sandbox.backend` follow deepagents'
backend protocol and change with it.

Since 0.3.1: `adk.sandbox.SandboxView` / `ModeGate` / `views(sandbox)` (one agent's read-only or writable view of a
shared sandbox), the optional protocol member `workdir`, `adk.sandbox.base.shape_output` (what `[exec_output]` uses),
and in `adk.swarm` `Swarm(sandbox=, context_roles=, plan_context=)`, `Swarm.role_sandbox`, `Swarm.gets_context`,
`Swarm.close()`, `Role(sandbox=, agent_options=)`. See [swarm.md](swarm.md) and [spec.md](spec.md).

## Command line

| Command | Does | Exit code |
|---|---|---|
| `adk new NAME [-o agent.toml]` | Writes a starter file, never over an existing one | 0, 1 |
| `adk run FILE [TEXT...] [--thread T] [--token T] [--continuous]` | Runs and prints the reply. Text from stdin if absent | 0 done, 1 error, 3 needs a person, 4 stopped |
| `adk serve FILE [--host H] [--port P]` | Serves | |
| `adk approve FILE RUN APPROVAL [--reject] [--note N]` | Answers | as `run` |
| `adk resume FILE RUN [--token T]` | Continues | as `run` |
| `adk check FILE` | Validates | 0, 1 |
| `adk schema` | Prints the spec's JSON Schema | 0 |

The token can also come from `ADK_TOKEN`.

## HTTP

Errors are `{"error": code, "detail"?: text}`, and never carry internal detail. `Authorization: Bearer <token>` per the
mode, except where it says public. Someone else's run is a 404.

| Route | Does |
|---|---|
| `GET /health` | Public. `{status, agent, version, adk}`; `status` is `ok` or `killed` |
| `GET /.well-known/agent-card.json` | Public. A2A 1.0 agent card, see below |
| `GET /auth/requirements` | Public. The mode and how to authenticate |
| `GET /capabilities` | What the agent has, and what it may do for this caller |
| `POST /runs` | `{input, thread_id?, continuous?}` → 202, the record |
| `GET /runs/{id}` | The record |
| `POST /runs/{id}/resume` | → 202. The caller's fresh token renews the human |
| `POST /runs/{id}/approve` | `{approval_id?, decision?: approve or reject, note?}` → 202 |
| `POST /runs/{id}/cancel` | The record |
| `POST /runs/{id}/message` | `{text}` → 202. The agent reads it before its next step |
| `GET /runs/{id}/events` | SSE. `id` is `seq`; send `Last-Event-ID` or `?after=` to continue. Ends with the run |
| `POST /kill` | The holder, or a token with no human. Stops everything, across restarts |
| `POST /webhook` | Only with `trigger.webhook`. `X-ADK-Signature: sha256=<HMAC of the body>`. Autonomous run |

A run's human or holder may use it, as may a token with no human (the agent's own identity or the host's service token).

### The agent card and A2A

The card's field names come from the A2A 1.0 proto, in its JSON form (`supportedInterfaces`, `securityRequirements`,
and so on). It describes the agent for discovery. `/runs` is **this kit's own API, not an A2A binding**, so the card
declares `protocolBinding: "ADK+HTTP"`, as the proto's open string allows. A generic A2A client can read the card but
cannot call `message:send` here.

### One server per state dir

`adk serve` takes a lease on its state dir and refuses to start if a live process holds it. On start, runs left
`running` or `idle` continue from their checkpoints. A schedule's run that ended on a limit is not replaced, so a
restart never refills a budget: use a new state dir, or raise the limit and start a run yourself.
