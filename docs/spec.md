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
| `memory` | `[]` | `AGENTS.md`-style files loaded into the prompt, read-only |
| `mcp` | `[]` | MCP servers, see below. A bare name reads `ADK_MCP_<NAME>_URL` |
| `permissions` | `[]` | The most this agent may ever do |
| `deny` | `[]` | Never allowed; deny wins |
| `approvals` | `[]` | Permissions or tool names that need a person's yes. Patterns such as `report:*` work |
| `trigger` | manual | See below. `trigger = "manual"` also works |
| `limits` | see below | |
| `subagents` | `[]` | See below |
| `telemetry` | see below | |
| `auth` | `none` | See [auth.md](auth.md) |
| `holder` | none | `{id, roles, permissions, denied}`. Who answers for this agent. Required once auth is on, here or as a token claim |
| `permission_map` | none | `{roles, tools, allowances}`. See [auth.md](auth.md) |
| `pricing` | `{}` | Model name to `{input, output, cache_read?, cache_write?}`, USD per million tokens |
| `checkpoint` | SQLite in the state dir | `sqlite:///path` or `postgresql://...`. Env: `ADK_CHECKPOINT` |

Files the agent writes live in its checkpointed state, not on your disk, unless you give it a tool that does otherwise.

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
| `retry_backoff_seconds` | 2 | Doubles each time, at most 60 |
| `tool_output_chars` | 40000 | Longest tool output kept in context. 0 is no cap |
| `trim_at_tokens` | 120000 | Above this estimate, old tool outputs become one-line stubs. 0 is off |
| `max_turns` | none | A continuous run stops with `limit_turns` after this many turns |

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

## `[telemetry]`

| Field | Default | Meaning |
|---|---|---|
| `capture` | `"preview"` | `metadata`: no previews. `preview`: redacted tool previews. `full`: also prompts, and only if the agent holds `telemetry:capture_full` |
| `jsonl` | none | Appends every event to this file |
| `otel` | `true` | Emits spans. A no-op unless the host configures an OTel SDK |

## Environment

| Variable | Meaning |
|---|---|
| `ADK_ENV` | `production` refuses auth `none`, the scripted model, and plain-http issuers |
| `ADK_MODEL`, `ADK_MODEL_HIGH`, `ADK_MODEL_MID`, `ADK_MODEL_LOW` | Model ids |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL` | Providers and gateways |
| `ADK_PRICES`, `ADK_CHECKPOINT`, `ADK_TOKEN` | See above |

`ADK_MODEL=scripted:first reply|second reply` runs offline, with no key.
