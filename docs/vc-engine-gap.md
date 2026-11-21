# Product engine gap audit

The aim: ADK is the one agent engine, and a product engine (here `vc_engine`, a code-building product on the same
deepagents 0.7.32) becomes a thin layer on top of it, with no forked copies of generic agent code. This table lists what
the product engine does that ADK 0.1.0 did not, and what happened to each item in ADK 0.2.0.

Product paths are relative to the `vc_engine/` package; ADK paths to `src/adk/`. Line numbers are as audited
(product engine: its `assistant` worktree on 2026-11-21; ADK: this branch).

Decisions: **added** (generic, now in ADK), **has** (ADK already did it, possibly better), **product** (stays in the
product: it is about that product's domain, UI or host), **dropped** (not worth carrying).

## Limits (`middleware/limits.py` and ADK `Limits`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Steps, time and cost checked before every model call, sub-agents included | `middleware/limits.py:44-54` | yes, `middleware.py:69`, `context.py` `check_limits` | has (ADK adds end date, per-turn budgets, unpriced-model fail-closed) |
| One wrap-up note to the main agent at 80 % | `middleware/limits.py:56-60` | yes | has (product text names its own `finish` tool: product) |
| Soft time budget: notes with time used/left at 50/80/100/150 %, never a stop | `middleware/limits.py:68-82` | no | **added**: `limits.soft_seconds`, `middleware.py:101` `soft_note`, event `limit.soft` |
| Step cap per "lane" (size class of the job) | `middleware/limits.py:33-35` | no | product: the product picks `limits.max_steps` per job when it builds the spec |

## Inbox / steering (`middleware/inbox.py` and ADK `Inbox`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Messages read before the next main-agent model call; sub-agents never read them | `middleware/inbox.py:52-70` | yes, `middleware.py:119` | has |
| Steering text: acknowledge in one line, then change course, add or answer | `middleware/inbox.py:20-22` | plain header only | **added**: `middleware.py:36` `STEER` |
| Blank messages skipped | `middleware/inbox.py:46` | no | **added**: `middleware.py:119` |
| A message that arrives after the last model call is answered in one more turn, not lost | `runner.py:479-488` | no (it stayed unread and the run ended `done`) | **added**: `runner.py:265` |
| Messages come from a host `drain()` source | `middleware/inbox.py:35-49` | `Runner.message()` / `POST /runs/{id}/message` | has (different shape, same job) |
| Stable message ids `inbox-<id>` | `middleware/inbox.py:48` | no | dropped: ADK drains a durable record and saves before the call |
| Known pitfalls sent once per turn | `middleware/inbox.py:64-68` | no | **added** as pitfalls, below |

## Context guard (`middleware/context_guard.py` and ADK `ContextGuard`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Tool output capped once, when it enters the context (head + tail) | `middleware/context_guard.py:28-35`, `:51-55` | yes, also for `Command` results and block lists | has |
| Over a token estimate, old tool outputs become one-line stubs, same message ids | `middleware/context_guard.py:57-81` | yes | has |
| Trim event reports tokens saved | `middleware/context_guard.py:73`, `:80` | `tokens_before`, `stubbed` only | **added**: `tokens_saved`, `middleware.py:169` |

## Redaction (`middleware/redaction.py` and ADK `redaction.py` / `Redaction`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Token-shape regexes and secret-looking env values masked | `middleware/redaction.py:16-44` | yes, same list | has |
| The host's own token shapes | `middleware/redaction.py:23-27` (its platform's token prefixes) | no | **added** as a hook: `redaction.add_patterns`, `redaction.py:42`; the product registers its own shapes |
| Exact secret values that were never in the environment (`extra`) | `middleware/redaction.py:46-54` | no | **added**: `redaction.add_values`, `redaction.py:50` (values under 8 characters ignored) |
| Redacting wrappers around the event sink and span sink | `middleware/redaction.py:68-91` | every event redacted in `Telemetry.emit` | has |

## Self-heal (`middleware/selfheal.py` and ADK `SelfHeal`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Transient model errors retried with exponential backoff; stop checked before sleeping | `middleware/selfheal.py:40`, `:74-90` | yes | has |
| Backoff cap is a setting | `middleware/selfheal.py:71`, `:84` | fixed 60 s | **added**: `limits.retry_backoff_max_seconds`, `middleware.py:338` |
| Tool exception becomes a hint chosen by the kind of error (arguments, timeout, not found) | `middleware/selfheal.py:48-60` | one generic hint | **added**: `middleware.py:365` `hint_for` (also permission errors) |
| A dead sandbox container is recreated once and the call repeated | `middleware/selfheal.py:100-111` | no | product: sandboxes are the product's; it adds this through the extension hook (`Agent(middleware=...)`) |

## Telemetry (`middleware/telemetry.py`, `events.py`, `context.py` and ADK `ToolTelemetry` / `telemetry.py`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Per model call: tokens, cache reads, cost | `middleware/telemetry.py:63-94` | yes, from a callback that also sees sub-agents, retries and the summarizer | has |
| Per-call credits in the product's own currency | `middleware/telemetry.py:81` | no | product: a host sink computes it from `model.call` |
| Tier/provider/credential name on every model span | `middleware/telemetry.py:66`, `model_tiers.py:471` | model name only | dropped for now: needs the model resolver to tag models; see "not done" |
| `tool` "started" event before the call runs | `middleware/telemetry.py:125` | completion only | **added**: `tool.start`, `middleware.py:286` |
| `write_todos` becomes a `todo` event with the items | `middleware/telemetry.py:115-121` | no | **added**: `todo`, `middleware.py:285` (items only above `metadata` capture) |
| Full tool output on the span, opt-in, redacted | `middleware/telemetry.py:150-151` | previews only | **added**: `output` (40,000 characters) on `tool.call` with `capture = "full"`, `middleware.py:304` |
| `task` calls as `worker-N` / `reviewer` labelled events | `middleware/telemetry.py:155-178`, `context.py:59-112` | `subagent.start/end` with type and call id | product: labels are UI |
| Plan-card step sync and "no build tool before a plan" | `middleware/telemetry.py:96-105`, `:122-123` | no | product (its card and build tools); the generic plan-first is below |
| Main agent's text streamed as `milestone`/`message` events | `events.py:53-83` | `run.output`; completions with full capture | not done, see below |
| The product's event contract (`milestone`, `worker`, `preview`, ...) | `events.py:18-31` | ADK event types | product: a host sink maps ADK events to its contract |

## Permissions (`middleware/permissions.py` and ADK `Authz` + `Approvals`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| A gated call pauses on a LangGraph `interrupt()`; the run waits, then resumes with the answer | `middleware/permissions.py:357-382` | yes, `Approvals` inside `Authz` | has (ADK also re-checks permissions on resume) |
| A tool can flag itself as needing a yes (`metadata["needs_confirmation"]`) | `middleware/permissions.py:202-203`, `:321` | spec patterns only | **added**: `@needs_approval` and the metadata flags, `authz.py:104-118`; shown in `capabilities()` |
| "Always allow (this chat)": a yes remembered per thread | `middleware/permissions.py:117-140`, `:380-381` | approve / reject only | **added**: decision `always`, kept per thread AND principal (`RunStore.allowed/allow`, `context.py`), event `approval.remembered`. Threads are owned by their first principal (`ThreadForbidden`, HTTP 403). Permissions are still enforced on every call |
| Free-text answer | `middleware/permissions.py:143-156` | `note` | has |
| Ask mode: everything but reads asks, reads judged by tool-name regex | `middleware/permissions.py:41-76`, `:335-336` | permissions and approval patterns | product: name heuristics belong to its tool set; ADK gates by declared permission (`approvals = ["*:write"]`) |
| Name-regex "sensitive" tools ask, fail closed; flow-tool allowlist | `middleware/permissions.py:173-185`, `:230-240` | undeclared tools are denied once a permission map exists | product |
| Sub-agents cannot ask; a gated call there is refused | `middleware/permissions.py:397-400` | sub-agents may ask | product choice; a product can refuse in a sub-agent factory middleware |
| Two-step confirm codes from a host API; router tools; solution ownership; repository push rules | `middleware/permissions.py:388-433`, `:213-227`, `:283-316`, `:278-281` | no | product |
| Card wording (title per action class) | `middleware/permissions.py:79-102` | no | product (UI) |

## MCP (`tools/mcp.py` and ADK `mcp.py`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Servers only from an allowlist | `tools/mcp.py:26-40` | servers are only those the spec declares | has |
| Host-side servers must be stdio and declare `"network": false` | `tools/mcp.py:31-37` | no | product: a sandbox policy of that product's host |
| Sync wrapper around async MCP tools | `tools/mcp.py:43-53` | ADK is async throughout | dropped |
| One failing server does not hide the others; attach timeout; errors redacted; per-server permission; agent token | not present | yes, `mcp.py` | has (ADK is ahead) |

## Models (`model_tiers.py`, `key_pool.py` and ADK `models.py`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Tiers high / mid / low, env bootstrap, built-in defaults per provider | `model_tiers.py:30-60`, `:297-349` | yes, `models.py` | has |
| A missing tier falls back to another | `model_tiers.py:38-42` | `ADK_MODEL_<TIER>`, then `ADK_MODEL`, then the defaults | has |
| A tier per role (main, worker, reviewer, plan) | `model_tiers.py:71-75` | spec `model`, sub-agent `model`, and now `plan.model` | has / added (`plan.model`) |
| Keys from the host's credential store, never the process env | `model_tiers.py:352-394` | `Agent(model=..., models={...})` takes built model objects | has (the host builds the client) |
| A pool of gateway keys with failover and cooldown; gateway spend metadata | `key_pool.py:139`, `model_tiers.py:396-457` | no | product (its gateway); passed in as a model object |
| Offline scripted model | `model_tiers.py:304-311` | `scripted:` / `ScriptedModel` | has |

## Runner, context and events (`runner.py`, `context.py`, `planner.py`, `events.py` and ADK `runner.py` / `context.py`)

| Behaviour | Product path:line | ADK before | Decision |
|---|---|---|---|
| Plan first: one cheap call writes the plan before any agent runs | `planner.py:172-177`, `runner.py:301-342` | no | **added**: `[plan]`, `planner.py:114`, `runner.py:397` |
| Auto-approve, or wait for a person | `runner.py:333-342` | no | **added**: `plan.approval`, through the approval API (`approve(run_id, "plan", ...)`), `runner.py:414-475` |
| An edited plan is accepted | `runner.py:303-308` (`run.plan`) | no | **added**: `approve(..., plan=[...])`, source `edited` |
| Revise by instruction (one more cheap call) | `planner.py:180-193`, `runner.py:309-319` | no | **added**: decision `revise` with a `note`, `planner.py:124` |
| The work starts from a fresh context: request + approved plan (+ brief), not the transcript | `runner.py:421-468`, `planner.py:236-246` | no | **added**: `plan.fresh_context`, `RunRecord.graph_thread`, `planner.py:79` |
| A failed or unreadable plan call falls back to a plan made from the request | `planner.py:196-200` | no | **added**: `planner.py:72` |
| A question needs no plan | `planner.py:120-121` | no | **added**: `{"needs_plan": false}` runs as unplanned |
| The plan's full detail per step, database flag, card rendering | `planner.py:81-107`, `:218-233` | no | product (its card) |
| "No build tool before a plan" guard | `planner.py:204-215` | no | product |
| Parallel cap on sub-agent tasks | `middleware/parallel_cap.py:16-38` | no | **added**: `limits.max_parallel_tasks`, `middleware.py:382`. ADK answers the extra calls instead of rewriting the reply, so the transcript stays valid for every provider |
| Known pitfalls in the prompt | `middleware/pitfalls.py:13-34` | no | **added**: spec `pitfalls` files + `Agent(pitfalls_from=fn)`, `pitfalls.py`, `runner.py:477` |
| Checkpointed thread, resume after a crash, stop flag | `runner.py:86-120` | yes, plus a progress watchdog and a kill switch | has |
| Turn types (chat, document, ask, design board) routed before any agent | `chat_turn.py:63`, `doc_turn.py:42`, `design/board.py:264` | no | product, on the new extension hook: `run(..., plan=False, meta={"kind": ...})` and middleware that reads `ctx.run.meta` |
| Thread-safe counters (`lock`) | `context.py:131` | async, one loop | dropped |

## Extension point

The product engine adds its own middleware (finish gate, checks, theme guard, fast lane; `agent/master.py:198-213`)
and tools. ADK 0.1.0 had no hook for that. ADK 0.2.0 adds the smallest one:

- `Agent(middleware=[...])`: an `AgentMiddleware` instance (main agent only), or `factory(ctx, main)` called every turn
  for the main agent and for the sub-agents' stack. It runs innermost, after limits, permissions, approvals and
  redaction. Tools it brings (`AgentMiddleware.tools`) are enforced like any other tool. `middleware.py:420`.
- `run(..., meta={...})`: the product's own labels on the run (`RunRecord.meta`), for its middleware.
- `run(..., plan=True/False, brief="...")`: per-run planning and background.

## Not done

- Model telemetry does not carry the tier or provider: ADK resolves a tier to a model id, but an injected model object
  has no tier. A host can tag models and map them in a sink.
- The main agent's text is not streamed as events while it works (`events.py:53-83`); a host reads `run.output`, or
  completions with `capture = "full"`.
- Sandboxes, lanes, plan-card details, credits, the product's event contract and its permission heuristics stay in the
  product by design.
