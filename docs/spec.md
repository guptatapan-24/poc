# Spec reference

`agent.toml`, or the same fields in Python. Only `name` and `prompt` are required. `adk schema` prints the JSON Schema,
and `adk check agent.toml` validates a file without running anything. Unknown settings are errors, so a typo never
silently drops a limit.

## Top level

| Field | Default | Meaning |
|---|---|---|
| `name` | required | Letters, digits, `-`, `_`; up to 64 characters |
| `prompt` | required | The system prompt |
| `description` | `""` | Shown on the agent card. The prompt never is |
| `version` | `"0.1.0"` | Shown on the agent card |
| `model` | `"mid"` | `high`, `mid`, `low`, or an id like `openai:some-model` |
| `skills` | `[]` | Folders that hold skill folders with `SKILL.md`. Read-only at `/skills/<n>/` |
| `knowledge` | `[]` | Folders mounted read-only at `/knowledge/<n>/` |
| `memory` | `[]` | `AGENTS.md`-style files loaded into the prompt, read-only. Only the file is mounted, never its folder |
| `pitfalls` | `[]` | Files of known pitfalls, one per line, added to the main agent's prompt every turn. See below |
| `mcp` | `[]` | MCP servers, see below. A bare name reads `ADK_MCP_<NAME>_URL` |
| `permissions` | `[]` | The most this agent may ever do |
| `deny` | `[]` | Never allowed; deny wins |
| `approvals` | `[]` | Permissions or tool names that need a person's yes. Patterns such as `report:*` work |
| `trigger` | manual | See below. `trigger = "manual"` also works |
| `limits` | see below | |
| `subagents` | `[]` | See below |
| `plan` | off | Plan first. See below |
| `surface` | everything | Which tools the model sees, where it may write, and whether deepagents' base prompt is sent. See below |
| `endpoint` | the process env | This agent's own model endpoint: env var names for the base URL and key, and its tiers. See below |
| `telemetry` | see below | |
| `auth` | `none` | See [auth.md](auth.md) |
| `holder` | none | `{id, roles, permissions, denied}`. Who answers for this agent. Required once auth is on, here or as a token claim |
| `permission_map` | none | `{roles, tools, allowances}`. See [auth.md](auth.md) |
| `pricing` | `{}` | Model name to `{input, output, cache_read?, cache_write?}`, USD per million tokens |
| `checkpoint` | SQLite in the state dir | `sqlite:///path` or `postgresql://...`. Env: `ADK_CHECKPOINT` |
| `workspace` | none | A folder the file tools work in. `workspace = "dir"` or a table, see below and [workspace.md](workspace.md) |
| `sandbox` | none | Where the `execute` tool runs commands. See below and [sandbox.md](sandbox.md) |
| `exec_output` | off | Shape `execute` output before the model sees it (head, failure lines, tail, a cap). See below |

Files the agent writes live in its checkpointed state, not on your disk, unless you give it a `workspace` or a tool
that does otherwise.

For Postgres: install `adk[postgres]`, and use a direct connection, never a transaction pooler such as PgBouncer. On
Windows, psycopg needs a selector event loop, so run it there through `asyncio.run(..., loop_factory=asyncio.SelectorEventLoop)`.

## `[limits]`

| Field | Default | Meaning |
|---|---|---|
| `max_steps` | 200 | Model calls, sub-agents included |
| `max_seconds` | 3600 | Active seconds. Waiting between turns does not count |
| `max_spend_usd` | none | Needs a known price, see below |
| `end_date` | none | No model call after this moment. No timezone means UTC |
| `per` | `"run"` | `"turn"` gives every turn a fresh steps, seconds and spend budget |
| `stall_seconds` | 300 | No progress for this long restarts from the checkpoint |
| `max_failures` | 3 | Consecutive failures before the run pauses and calls `on_pause` |
| `model_retries` | 4 | Retries of a transient model error |
| `retry_backoff_seconds` | 2 | Doubles each time, at most `retry_backoff_max_seconds` |
| `retry_backoff_max_seconds` | 60 | The longest wait between two model retries |
| `tool_output_chars` | 40000 | Longest tool output kept in context. 0 is no cap |
| `trim_at_tokens` | 120000 | Above this estimate, old tool outputs become one-line stubs. 0 is off |
| `max_turns` | none | A continuous run stops with `limit_turns` after this many turns |
| `soft_seconds` | none | A soft time budget. The agent is told the time used and left at 50, 80, 100 and 150 % of it, once each. Never a stop: `max_seconds` is |
| `max_parallel_tasks` | none | Most sub-agent `task` calls started from one model reply. The others are answered "not started, start it after these finish" |

**Spend fails closed.** With `max_spend_usd` set, a model with no known price stops the run with
`limit_spend_unpriced` after its first call. A price comes from a gateway (`cost_usd` in response metadata or the
`x-litellm-response-cost` header), from `[pricing]`, or from the `ADK_PRICES` env var as JSON in the same shape.

**Progress** means something new from the model or a tool. The same call with the same result again is not progress,
however alive the agent looks. On a schedule, repeats are only counted within a turn, because the same "all quiet" on
every firing is healthy.

## `[trigger]`

| Field | Default | Meaning |
|---|---|---|
| `every` | none | `"15m"`, `"1h"`, `"30s"`, `"1d"` or seconds |
| `cron` | none | Five fields, UTC. Excludes `every` |
| `webhook` | `false` | Enables `POST /webhook`. Needs `secret_env` |
| `secret_env` | none | Env var with the HMAC secret |
| `input` | `"Do your scheduled work now."` | The message of a turn no person sent |
| `continuous` | `false` | Manual runs keep taking turns; the agent gets a `goal_done` tool to end them |
| `idle_backoff` | none | A continuous run waits this long between turns (`"30s"`, `"5m"`). A turn with nothing new is then not a failure: the next wait doubles |
| `idle_backoff_max` | `idle_backoff` | The longest wait. A turn that found something new starts again from `idle_backoff` |

The idle back-off applies only to continuous runs without `every` or `cron`. Waiting is idle: it spends nothing and does
not count against `max_seconds`, but the end date and a stop still end the wait.

`every` and `cron` run under `adk serve`, as one long-lived run on one thread. The webhook payload reaches the model as
data, in a clearly marked block, but no marking stops every prompt injection: give webhook agents narrow permissions.

## `[[mcp]]`

| Field | Default | Meaning |
|---|---|---|
| `name` | required | Tools become `<name>_<tool>` |
| `url` or `command` | one of them | `command` runs over stdio |
| `transport` | from the above | `stdio`, `streamable_http`, `sse`, `websocket` |
| `args` | `[]` | For `command` |
| `env`, `headers` | `{}` | Values like `env:NAME` read the environment |
| `use_agent_token` | `false` | Sends the agent's client_credentials token as Bearer |
| `permission` | none | Every tool of this server requires it |
| `required` | `false` | A failed attach ends the run. Otherwise it is reported, retried next turn, and the others still work |

## `[[subagents]]`

| Field | Default | Meaning |
|---|---|---|
| `name`, `description`, `prompt` | required | |
| `model` | the agent's | Tier or id |
| `tools` | all of the agent's | Tool names |
| `skills` | `[]` | Non-empty: it also sees the agent's skill mounts |

The general-purpose sub-agent deepagents offers is always present. Every sub-agent runs under the same enforcement,
limits and telemetry as the agent.

## `[plan]`

Plan first: before any agent runs, one model call writes a short plan. The engine approves it (`approval = "auto"`) or
a person does, through the same approval API as a gated tool call (approval id `plan`): approve it as it is, approve an
edited list of steps, ask for a revision with a note (one more planning call, then it waits again), or reject it, which
ends the run as `cancelled`. The work then starts from a fresh context: the request, the approved plan and the run's
`brief`, nothing else. A plain question (the planner answers `{"needs_plan": false}`) runs as if planning were off. An
unreadable or failed planning call falls back to a one-step plan made from the request's first sentence.

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Plan the first turn of every run. A run can override it: `run(..., plan=True/False)` |
| `model` | the agent's | Tier or id of the planning call. A cheap tier (`"low"`) is the usual choice |
| `approval` | `"auto"` | `"person"` waits for a yes on the plan (`waiting_approval`, approval id `plan`) |
| `fresh_context` | `true` | The work runs on a checkpoint thread of its own (`graph_thread`), without the thread's earlier transcript. `false` keeps the thread's history and only replaces the first message |
| `max_steps` | 8 | Most steps in a plan; longer plans are cut |
| `instructions` | `""` | Added to the planner's prompt: what a good plan looks like for this agent |

The planning call counts like any other: a step against `max_steps`, its tokens and cost, and a `model.call` event with
`purpose: "plan"`.

## `[surface]`

A lean agent: a role in a team should cost only what it uses. The defaults change nothing.

| Field | Default | Meaning |
|---|---|---|
| `offered` | all | Allow-list of tool names the model sees, deepagents' built-ins included (`ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep`, `execute`, `write_todos`, `task`). A tool not listed is not offered, and a call to it is refused (`tool.call` status `denied`, reason `not_offered`). Order is kept, so the prompt prefix stays stable for the provider's cache |
| `builtin_prompt` | `true` | `false`: the main agent's model gets only this agent's prompt (plus knowledge and pitfalls notes), not deepagents' base prompt and its todo, file and sub-agent sections. Skills and memory are still added |
| `writable` | anywhere | Path patterns the agent may write (`"/tests/**"`, `"**/test_*.py"`). A write elsewhere, or a write whose path is missing, is refused (reason `not_writable`); `..` cannot escape. With `writable` set, `execute` is refused on a writable sandbox, since a shell writes anywhere; on a read-only sandbox (its `readonly` flag, `[sandbox] read_only`) it is allowed, governed by `sandbox:exec` alone |
| `write_tools` | `[]` | The product's own tools that write the file named by their `file_path` or `path` argument, so `writable` applies to them too (tool metadata `adk_writes = True` does the same) |
| `descriptions` | `{}` | Shorter descriptions for offered tools, by name |

`[surface]` narrows; it never grants. Permissions, `deny`, approvals and redaction still apply to every call.
Built-in tool names stay reserved: to use your own `grep`, take the built-in away (leave it out of `offered`) and give
yours another name.

## `[endpoint]`

Where this agent's models are, instead of the process-wide `OPENAI_*` / `ANTHROPIC_*` variables, so two agents in one
process can use two gateways. Only env var names are written here, never a key.

| Field | Default | Meaning |
|---|---|---|
| `provider` | `"openai"` | `openai` (any OpenAI-compatible gateway) or `anthropic` |
| `base_url_env` | none | The env var that holds the base URL |
| `api_key_env` | required | The env var that holds the API key |
| `tiers` | `{}` | Tier (`high`, `mid`, `low`) to the model name on this endpoint. A tier not listed falls back to `ADK_MODEL_<TIER>` / `ADK_MODEL` |
| `temperature` | provider default | Sampling temperature (0-2) of every model built on this endpoint; 0 for repeatable runs |
| `timeout` | client default | Seconds one model request may take |
| `max_retries` | 0 | The client's own retries of a failed request. ADK retries transient errors itself (`limits.model_retries`), so keep this low |
| `options` | `{}` | Per tier or model name: `{temperature, timeout, max_retries}` overriding the three above (`[endpoint.options.high] temperature = 0.3`). A tier entry wins over a model-name entry |

```toml
[endpoint]
api_key_env = "TEAM_GATEWAY_KEY"
base_url_env = "TEAM_GATEWAY_URL"
tiers = { high = "big-model", mid = "mid-model", low = "small-model" }
temperature = 0
timeout = 180

[endpoint.options.high]
timeout = 300
```

A model object passed in Python (`Agent(model=...)`, `models={...}`) still wins.

## Pitfalls

`pitfalls = ["pitfalls.md"]` adds known pitfalls, lessons from earlier runs, to the main agent's prompt every turn. One
per line; blank lines, `#` comments and list markers (`- `, `* `) are ignored. In Python, `Agent(pitfalls_from=fn)` adds
`fn(run) -> list[str]` on top, for lessons kept in a database. At most 8 items of 300 characters, 1,500 in all, whatever
the sources send. A callable that raises is reported as `pitfalls.failed` and the turn goes on without its items.

## `[telemetry]`

| Field | Default | Meaning |
|---|---|---|
| `capture` | `"preview"` | `metadata`: no previews. `preview`: redacted tool previews. `full`: also prompts, and only if the agent holds `telemetry:capture_full` |
| `jsonl` | none | Appends every event to this file |
| `model_text` | `false` | `true`: `model.text` events carry what the model says (cut at 4,000 characters) with capture `preview` too; with `full` they always do. Streamed as `delta` events when the provider streams |
| `otel` | `true` | Emits spans. A no-op unless the host configures an OTel SDK |

## `[workspace]`

`workspace = "dir"` is short for `[workspace] path = "dir"`. Details: [workspace.md](workspace.md).

| Field | Default | Meaning |
|---|---|---|
| `path` | required | The folder, relative to the agent file's folder. It must exist and not be a link |
| `read_only` | `false` | Nothing in it is ever written, by the file tools or a sandbox |
| `protect` | `[".git"]` | Paths or globs never written. A docker sandbox mounts existing ones read-only |
| `max_file_bytes` | 2000000 | Larger files are neither read nor written |
| `allow_git` | `false` | Let the agent write a `.git` folder. Off: a path through `.git`, in any spelling the filesystem treats as the same, is never written |

## `[sandbox]`

Details, the protocol and both backends: [sandbox.md](sandbox.md). The agent needs `sandbox:exec` to run commands;
`sandbox_network` needs `net:allow` and always a person's yes.

| Field | Default | Meaning |
|---|---|---|
| `backend` | required | `docker` (a local container; needs `workspace`) or `http` (a central sandbox service) |
| `image` | docker: required | Pulled if missing, never built |
| `name` | `adk-<name>` | The container name (docker) or the ref (http) |
| `network` | `false` | docker: start with network |
| `read_only` | `false` | The sandbox cannot write its workspace |
| `timeout` | 600 | Seconds a command runs when it does not say |
| `max_timeout` | 1800 | The longest a command may ask for |
| `memory`, `cpus`, `pids` | `1g`, `1`, 256 | docker caps |
| `max_containers` | 3 | docker: ADK sandboxes on this machine; above it a new one is refused |
| `user`, `env`, `volumes`, `pull` | none, `{}`, `{}`, `true` | docker: run as, plain env (no secrets), named volume to path inside, pull a missing image |
| `url` / `url_env` | http: one required | The service's base URL, or the env var holding it |
| `key_env` | http: required | The env var holding the client key |
| `act_as_env` | none | http: the env var naming the person calls act for |
| `remote_workspace` | http: required | The workspace folder as the service sees it |
| `idle_seconds` | none | http: ask the service to reap it sooner when idle (60 or more) |

## `[exec_output]`

Off unless set: then every `execute` result is shaped before the model sees it, so a test run of 3,000 lines costs a
few hundred tokens instead of tens of thousands. The exit code is always kept (it is added after the shaped text), and
the `exec.*` events still carry the real output. Per role in a swarm: `Role(..., spec={"exec_output": {...}})`.

| Field | Default | Meaning |
|---|---|---|
| `head` | 15 | First lines kept |
| `tail` | 40 | Last lines kept |
| `failure_lines` | 30 | Most lines kept from the middle that match `failure_pattern` (failures, errors, assertions, summaries). 0: none |
| `failure_pattern` | ADK's (`adk.spec.DEFAULT_FAILURE_PATTERN`) | A regular expression (multi-line mode) of a failure line |
| `max_chars` | 3500 | The shaped text is cut to this many characters, head and tail kept. 0: no cap |
| `line_chars` | 300 | Longer lines are cut. 0: no cap |

Output with no more than `head + tail` lines is passed on as it is (only over-long lines are cut).

## Environment

| Variable | Meaning |
|---|---|
| `ADK_ENV` | `production` refuses auth `none`, the scripted model, and plain-http issuers |
| `ADK_MODEL`, `ADK_MODEL_HIGH`, `ADK_MODEL_MID`, `ADK_MODEL_LOW` | Model ids |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL` | Providers and gateways |
| `ADK_PRICES`, `ADK_CHECKPOINT`, `ADK_TOKEN` | See above |

`ADK_MODEL=scripted:first reply|second reply` runs offline, with no key.
