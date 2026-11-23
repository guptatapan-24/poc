# ADK

```bash
pip install dist/adk-*.whl          # `uv build` makes the wheel
export ANTHROPIC_API_KEY=...        # or OPENAI_API_KEY

adk new my-agent                    # writes agent.toml: a name and a prompt
adk run agent.toml "hello"          # runs it
adk serve agent.toml                # serves it over HTTP
```

Or one Python file:

```python
from adk import Agent
print(Agent(name="my-agent", prompt="You are helpful.").run("hello").output)
```

That is the whole thing. Everything else is optional, in that same file, with safe defaults.

## What you get without asking

ADK is a thin layer on [LangChain deepagents](https://github.com/langchain-ai/deepagents). There are no agent
categories: a monitoring agent is simply a read-only agent on a schedule.

| | Default |
|---|---|
| Limits | 200 model calls, one hour of work, retries on transient model errors |
| Telemetry | Every model and tool call as events, secrets redacted, prompts not recorded |
| Permissions | Enforced on every tool call, sub-agents included, the moment you declare any |
| Crashes | Every step is checkpointed (SQLite); `adk resume` continues a killed run |
| Stuck agents | A watchdog on progress, not liveness: restart from checkpoint, pause after 3 failures |
| Auth | `none` for development; refused outright when `ADK_ENV=production` |

## Adding things, one line at a time

```toml
name = "invoice-watcher"
prompt = "Check for new invoices and report anything odd."
model = "mid"                                 # high, mid, low, or an id
skills = ["skills"]                           # a folder of skill folders
knowledge = ["docs"]                          # mounted read-only
permissions = ["file:read", "report:write"]   # the most it may ever do
approvals = ["report:write"]                  # a person says yes first
trigger = { every = "15m" }                   # or { cron = "0 9 * * 1-5" }, or { webhook = true, secret_env = "..." }
limits = { max_steps = 300, max_seconds = 3600, max_spend_usd = 5, end_date = "2030-01-01T00:00:00" }

[[mcp]]
name = "files"
url = "http://localhost:9000/mcp"
permission = "file:read"
```

A mistake gets a plain answer:

```text
agent.toml needs fixing:
  line 4: `limits.max_stepz` is not a setting ADK knows. Check the spelling, or remove the line.
```

Your own tools are ordinary functions:

```python
from adk import Agent, requires

@requires("report:write")
def publish(text: str) -> str:
    """Publish a report."""
    return "done"

agent = Agent.from_file("agent.toml", tools=[publish])
agent.run("check today", user=token)   # or agent.serve()
```

## Plan first

```toml
plan = { enabled = true, model = "low", approval = "person" }   # or approval = "auto"
```

One cheap model call writes a short plan before any agent runs. A person approves it (as it is, edited, or after asking
for a revision), or the engine does. The work then starts from a fresh context: the request, the approved plan and the
run's `brief`. Nothing of the planning, and none of the thread's earlier transcript.

```python
run = agent.run("Add a search box", brief="A recipe site with 40 pages.")
run = agent.approve(run.id, "plan", plan=["Add the box", "Search titles only"])   # or "revise", note="..."; or "reject"
```

## Building a product on ADK

A product adds what is its own without forking ADK:

| | How |
|---|---|
| Its own middleware and tools | `Agent(middleware=[MyMiddleware(), lambda ctx, main: Other(ctx)])`. They run inside ADK's limits, permissions, approvals and redaction |
| What kind of turn this is | `agent.run(text, meta={"kind": "chat"}, plan=False)`; middleware reads `ctx.run.meta` |
| Lessons from earlier runs | `pitfalls = ["pitfalls.md"]`, or `Agent(pitfalls_from=fn)` |
| A tool that always asks first | `@needs_approval`; a person can answer `always` for the rest of the thread |
| Its own secret shapes | `adk.redaction.add_patterns([...])`, `add_values([...])` |
| A time budget the agent sees | `limits = { soft_seconds = 600 }` |
| At most N sub-agents at once | `limits = { max_parallel_tasks = 5 }` |

[docs/vc-engine-gap.md](docs/vc-engine-gap.md) is the audit that led to these: what a product engine needed, and where
each item now lives.

## Models

`model = "mid"` looks at `ADK_MODEL_MID`, then `ADK_MODEL`, then a built-in default for whichever of
`ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is set. Set `OPENAI_BASE_URL` or `ANTHROPIC_BASE_URL` to go through a gateway.

## Permissions in one sentence

**Effective permission = agent AND human AND holder, and deny wins.** The holder is who deployed the agent. A super
admin gets nothing beyond what the agent itself holds, and a reader using a powerful agent can still only read.

| Agent | Human | Holder | Result |
|---|---|---|---|
| read only | super admin | any | read only |
| full | read only | any | read only |
| full | none (autonomous) | writer | what the holder holds |
| any | any | removed | run pauses |

**Be honest about what this covers.** ADK enforces every tool *call*. Code inside your agent's process can reach
whatever that process can reach: a tool that opens a socket is not stopped by a permission map, and neither is an import.
Only tool-level enforcement is guaranteed. Review custom code before you deploy it, and give the process only the
network and credentials it should have.

## Running for a long time

"Continuous" means repeated checkpointed turns on one thread, never one endless model call. A run stops on goal done,
any limit, its end date, or the kill switch. An approval pauses only that thread. Two things to design for:

- A tool may run again after a crash if its result was not yet saved, so make tools with side effects idempotent.
- A single tool call longer than `limits.stall_seconds` (default 300) counts as no progress. Raise it for slow tools.

## More

- [docs/api.md](docs/api.md): the public Python API and the HTTP API; what a host can rely on
- [docs/spec.md](docs/spec.md): every setting
- [docs/auth.md](docs/auth.md): auth modes, tokens, permissions
- [docs/telemetry.md](docs/telemetry.md): events and sinks
- [docs/workspace.md](docs/workspace.md): a real folder as the agent's files, and its path rules
- [docs/sandbox.md](docs/sandbox.md): where commands run: the protocol, Docker and a central sandbox service
- [CHANGELOG.md](CHANGELOG.md): what changed in each version
- [examples/](examples): minimal, monitoring on a schedule, on behalf of a person

## Development

```bash
uv sync
uv run pytest        # offline: a scripted model drives the real deepagents graph
```

`scripts/check_names.py WORDLIST [ROOT]` fails on any word from a list you supply; the list stays out of the repo.
