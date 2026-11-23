# Run trace

Every run records a **trace**: a tree of steps saying what the run did, as one JSON document a product or a UI codes
against. Nothing in the product is needed for it: the runner and ADK's middleware record the run, plan first, every
model call and every tool call. A product adds its own steps, and an orchestrator (`adk.swarm`) passes one trace to
many runs so they land in one tree.

Every string is redacted with ADK redaction (and the run's extra `secrets`) and cut at 6,000 characters before it is
stored; lists are cut at 200 items. A trace can be saved, rendered and shared without carrying a secret.

## Where it is

```python
run = agent.run("fix the failing test")
trace = agent.trace(run.id)          # adk.trace.Trace, live or read back
trace.to_json()                       # deterministic text (keys sorted)
html = adk.trace.render_html(trace)   # a standalone page, see below
```

A run's own trace is written to `<state_dir>/runs/<run id>.trace.json` when it starts, when it waits (approval, plan,
pause) and when it ends. A run that recorded into a host's trace (`arun(..., trace=...)`) has none of its own:
`agent.trace(run_id)` is `None` and the host saves its trace.

## Recording into a host's trace

```python
from adk.trace import Trace

trace = Trace("the whole task", labels={"kind": "edit"})
step = trace.open("assign", "worker", "Make the change")
run = await agent.arun("Make the change ...", trace=trace, trace_step=step, trace_role="worker")
trace.close(step, status="ok" if run.status == "done" else "error", data={"output": run.output})
trace.add("verdict", "tester", "tests PASS", status="pass", data={"evidence": "..."})
trace.finish("done", {"rounds": 1})
trace.save("trace.json")
```

Without `trace_step`, the run opens an `assign` step of its own under the root and closes it when the run ends.

`Trace` API: `open(kind, role, title, *, parent, agent, group, start, data) -> id`, `close(id, *, status, end, tokens,
parts, data)`, `add(...)` (a finished step), `update(id, **data)`, `get(id)`, `children(id)`, `finish(status,
summary)`, `totals()`, `to_dict()`, `to_json()`, `save(path)`, `Trace.from_dict(data)`, `Trace.load(path)`. It is
thread-safe. A step without a parent goes under the root.

## Schema (version 1)

The JSON Schema is `src/adk/trace/trace.schema.json` (`adk.trace.schema_path()`, `adk.trace.schema()`).

```json
{"schema": "adk.trace", "version": 1, "run_id": "...", "labels": {}, "request": "...",
 "started": 1763700000.0, "ended": 1763700042.5, "status": "done",
 "summary": {"tokens": {"calls": 4, "in": 9120, "out": 610, "cached": 4096},
             "by_role": {"worker": {"calls": 2, "in": 6000, "out": 400, "cached": 4096}},
             "by_part": {"system": 800, "tools": 1200, "task": 300, "context": 2500, "history": 900, "tool_outputs": 3420}},
 "steps": [{"id": "s1", "parent": null, "role": "person", "agent": null, "kind": "task", "title": "Task started",
            "start": 1763700000.0, "end": 1763700042.5, "status": "ok", "group": null,
            "tokens": {"in": 0, "out": 0, "cached": 0}, "parts": {}, "data": {"request": "..."}}]}
```

| Step field | Meaning |
|---|---|
| `id` | `s1`, `s2`, ... in creation order; `s1` is the root |
| `parent` | The step it belongs to; `null` only for the root |
| `role` | Who took it: `person`, a role name (`trace_role`), or the agent's name |
| `agent` | The ADK agent (spec name) that took it, when one did |
| `kind` | `task`, `context`, `plan`, `assign`, `model`, `tool`, `edit`, `test`, `review`, `verdict`, `loop`, `done`, `error` |
| `status` | `running` until closed, then `ok`, `error`, `denied`, `pass`, `fail`, `approve`, `changes`, `unknown`, `done`, `not_done`, `stopped`, `cancelled`, `waiting` |
| `group` | Steps of one parallel group share it |
| `tokens` | `in`, `out`, `cached` (cache-read input tokens, when the provider says) |
| `parts` | Input tokens by part: `system`, `skills`, `memory`, `tools` (schemas), `task` (the first person message), `context` (text inside `<context>` / `<context-pack>` tags; `adk.telemetry.CONTEXT_TAGS`; nested or overlapping tags count once), `history`, `tool_outputs`. Estimated from characters and scaled to the provider's input total, so they add up to it exactly and none is negative |
| `data` | By kind, all optional: **model** `model`, `purpose`, `reply`, `tool_calls`, `tools_offered`, `messages`, `cost_usd`; **tool / edit** `tool`, `args` (full, redacted), `result`, `files` (edit), `source`; a refused call is a `tool` step with status `denied` and `reason`; **assign** `assigned`, `output`, `round`, `run_id`, `run_status`; **plan** `steps`, `risks`, `source`, `by`; **test** `command`, `exit_code`, `output`, `passed`; **verdict** `verdict`, `evidence` / `findings`, `round`; **loop** `back_to` (the step it loops back to), `findings`; **done** `answer`, `files`, `diff`, `reason` |

The trace's `status` is the honest outcome: `done` only when the work was done (for a swarm: every check and verdict
passed), else `not_done`, `error`, `stopped`, `cancelled`, or `running` / `waiting` while it goes on.

What is recorded by itself: the root `task` step, a `plan` step (plan first), a `model` step per model call (sub-agents
and the summarizer included), a `tool` or `edit` step per tool call (`edit` for `write_file`, `edit_file`, `delete`,
the tools in `surface.write_tools`, and tools with metadata `adk_writes`), a `denied` tool step for every refused call
(permissions, `[surface]`, a person's no), and a closing `done` / `error` step.

### Differences from the first format

The proof of concept's `trace.json` (no `schema` key, `version: 1`) is read by `Trace.from_dict` / `Trace.load`:

| First format | Here |
|---|---|
| kinds `request`, `prep`, `agent`, `loopback`, `answer` | `task`, `context`, `assign`, `loop`, `done` |
| top-level `workspace`, `mode`, `engine` | `labels` (a product's own keys) |
| no top-level `status` | `status`, the honest outcome |
| no `agent`, no `parts` on a step | both, always present |
| summary filled by the product | summary always has `tokens`, `by_role`, `by_part` |

## The HTML page

`adk.trace.render_html(trace)` returns one standalone page: a flow chart (inline SVG) laid out from the trace alone
(a parallel `group` side by side, a `loop` step drawn back to the step in `data.back_to`), a summary bar (outcome,
time, tokens, verdicts), tokens by role and by part, and a detail panel with each step's data when a node is clicked
(keyboard too). No network, no CDN and no clock: the same trace gives byte-identical HTML. Light and dark follow the
system, with a toggle. Strings are redacted again on the way in.

## Events beside the trace

`model.call` now carries `parts` (the same split, in tokens) and reads cache hits from the raw usage of
OpenAI-compatible providers too (`prompt_tokens_details.cached_tokens`, `prompt_cache_hit_tokens`). `model.text`
says what the model said: `delta: true` pieces while a streaming provider streams, then `delta: false` with the whole
reply. Its `text` is sent with `capture = "full"`, or with `telemetry.model_text = true` (cut at 4,000 characters);
otherwise only `chars`.
