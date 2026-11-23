# Telemetry

Every run reports what it does. All values are redacted before they reach any sink: known token shapes, and the values of
secret-looking environment variables. Full prompts are off by default.

## Sinks

- **Run store:** always, in `<state_dir>/runs/<id>.events.jsonl`. It feeds `/runs/{id}/events`.
- **OpenTelemetry:** spans through the OTel API, a no-op unless the host configures an SDK.
- **JSONL:** `telemetry.jsonl = "events.jsonl"`.
- **Your own:** anything with `emit(event: dict)`, passed as `Agent(sinks=[...])`. A sink that raises is logged and ignored.

## Event shape

```json
{"seq": 4, "ts": 1790000000.0, "run_id": "...", "agent": "helper", "type": "model.call", "data": {}}
```

`seq` counts per run and continues over restarts. `agent` is the agent or sub-agent that acted.

## Events

| Type | Data |
|---|---|
| `run.start` | `trigger, continuous, thread_id, human, holder, delegation` |
| `run.end` | `status, reason, turns, steps, tokens_in, tokens_out, spend_usd, active_seconds` |
| `run.paused` | `reason, failures` |
| `run.config_error` | `detail` |
| `turn.start`, `turn.end` | `turn, resumed`; `turn, steps, spend_usd` |
| `turn.failed` | `kind, detail, failures` |
| `model.call` | `model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, latency_ms, status, messages, purpose, context, parts`. On failure: `status, error, latency_ms, context`. With full capture: `prompt, completion`. `parts`: input tokens by part (system, skills, memory, tools, task, context, history, tool_outputs), scaled to the real input. A cache hit is read from the usage details, else from the raw usage of OpenAI-compatible providers |
| `model.text` | `delta, text, chars, purpose`: what the model said. `delta: true` pieces while a streaming provider streams, then `delta: false` with the whole reply. `text` only with capture `full` or `telemetry.model_text = true` (cut at 4,000 characters) |
| `model.retry` | `attempt, delay_s, error` |
| `tool.start` | `tool, call_id, args_preview`: before the call runs |
| `tool.call` | `tool, call_id, source, status, duration_ms, size_chars, args_preview, output_preview`. With full capture also `output` (up to 40,000 characters) |
| `tool.denied` | `tool, call_id, reason, args_preview`: a call that never ran: refused by permissions (`agent_lacks:...`, `run_denied:...`), by `[surface]` (`not_offered`, `not_writable`) or by a person (`rejected by a person`). Extension middleware with a method `on_tool_denied(ctx, tool, args, reason)` is called too |
| `todo` | `count, items` (`text, status`; no items with `metadata` capture): the agent wrote its todo list |
| `task.capped` | `call_id, cap`: a sub-agent task over `limits.max_parallel_tasks` was not started |
| `subagent.start`, `subagent.end` | `subagent, call_id`; also `status, size_chars` |
| `mcp.attach` | `server, ok, tools, error` |
| `exec.start`, `exec.output`, `exec.end` | A command in the agent's sandbox: `sandbox, timeout_s, command`; `sandbox, text` (redacted, at most one a second); `sandbox, status, exit_code, duration_ms, size_chars, truncated, output_preview`. No command, text or output with `metadata` capture. See [sandbox.md](sandbox.md) |
| `compaction` | `messages`. The summarizer's own call is a `model.call` with `purpose: "summarization"` |
| `context.trim` | `tokens_before, tokens_saved, stubbed` |
| `approval.requested`, `approval.answered` | `id, tool, permissions, args_preview` (the run record's approval also holds `args`: the full arguments, redacted, long strings cut at 20,000 characters); `tool, call_id, decision, by`. The plan's approval has `tool: "plan"` |
| `approval.remembered` | `tool, call_id`: a person had answered `always` for this tool on this thread |
| `plan.proposed`, `plan.approved` | `steps, source, revisions` (and `by` when approved); `title, plan, risks` unless capture is `metadata` |
| `plan.skipped`, `plan.failed`, `plan.revise_failed` | `reason`; `error`; nothing |
| `pitfalls.failed` | `error`: the host's pitfalls callable raised |
| `stall` | `kind` (`stalled` or `no_progress`), `detail, failures` |
| `resume`, `checkpoint.continue` | `was, ...`; `next` |
| `authz` | See [auth.md](auth.md) |
| `auth.rejected` | `reason, path`. Not tied to a run: `run_id` is `"agent"`. Sent to your sinks and OTel, not the run store |
| `limit.warning`, `limit.reached` | `limit, used`; `limit, detail` |
| `limit.soft` | `used_seconds, budget_seconds, mark`: the agent was told the time against `limits.soft_seconds` |
| `inbox.read` | `count`; `after_turn: true` when the messages came after the turn's last model call and start one more turn |
| `telemetry.capture_refused` | `reason` |

`source` is `builtin`, `custom`, `mcp:<server>`, `skill` (a file read under `/skills/`) or `subagent`. `status` is `ok`,
`error` or `denied`.

## Context breakdown

Each `model.call` carries `context`:

```json
{"estimated": true, "method": "chars/4",
 "tokens": {"system_prompt": 900, "skills": 200, "memory": 50, "tool_schemas": 1400, "messages": 300}}
```

The planning call of a plan-first run is a `model.call` with `purpose: "plan"`.

`input_tokens` and the other token counts are the provider's real totals. The breakdown is an **estimate** from the prompt
actually sent, and is labelled so. Skills and memory are told apart by the markers deepagents puts in the system prompt:
if a later deepagents changes them, those parts count as `system_prompt`. A pinned version protects this.

## Cost

`cost_usd` comes from the gateway if it reports one, otherwise from `[pricing]` or `ADK_PRICES`, and is `null` if unknown.
Cached and fresh input are priced apart.

## OpenTelemetry attributes

| Span | Attributes |
|---|---|
| `chat <model>` | `gen_ai.operation.name=chat`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_creation.input_tokens` |
| `execute_tool <tool>` | `gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`, `gen_ai.tool.call.id` |
| `invoke_agent <agent>` | `gen_ai.operation.name=invoke_agent` |
| `adk.<type>` | Every other event |

All carry `gen_ai.agent.name`, and `gen_ai.conversation.id` (the run id), plus each scalar of the event as `adk.<key>`.
Names checked against `opentelemetry-semantic-conventions` 0.66b2. Spans are written when the call ends, flat, with their
real start times; they are not nested into a parent.

## Capture modes

| `telemetry.capture` | Records |
|---|---|
| `metadata` | Sizes, timings, tokens, decisions. No previews |
| `preview` (default) | Also 300-character redacted tool previews |
| `full` | Also prompts and completions, and only if the agent holds `telemetry:capture_full`. Otherwise it falls back to `preview` and emits `telemetry.capture_refused` |

Redaction is pattern based and cannot catch everything, so treat a `full` capture as sensitive data.
