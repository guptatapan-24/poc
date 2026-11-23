# Swarm: a team with an honest verdict loop

`adk.swarm` runs a small team of agents from code, not from a model's choices. The order of work, the parallel
groups, the loop-back and the final status are decided by the swarm; the roles only do their part.

```
edit:      [context] -> coordinator plan -> worker(s) -> checks (the product's, e.g. tests)
           -> tester || reviewer (in parallel, fresh contexts) -> verdicts
           -> any FAIL / CHANGES / missing verdict / failed check: ONLY the findings and the current diff go back
              to the worker, at most max_rounds rounds -> done, or not done
research:  [context] -> coordinator plan (may split the question) -> researchers in parallel -> merged answer
review:    [context] -> coordinator plan -> reviewer (APPROVE / CHANGES) -> the report
```

```python
from adk.swarm import CheckResult, Role, Swarm

def checks(round_no, files):            # sync or async
    code, out = run_the_tests(files)
    return CheckResult(code == 0, out, "the test command")

swarm = Swarm(
    {"coordinator": Role(PLANNER, model="low"),
     "worker": Role(WORKER, name="coder", model="high", tools=[read, edit, run], write_tools=["edit"]),
     "tester": Role(TESTER, model="mid", tools=[read, run, edit], write_tools=["edit"], writable=["/tests/**"]),
     "reviewer": Role(REVIEWER, model="high", tools=[read])},
    state_dir=".state/swarm", checks=checks, diff=current_diff, files=changed_files, context=find_context,
    max_rounds=3)
result = await swarm.arun("make the failing test pass")     # mode="edit" | "research" | "review"
result.status          # "done" | "not_done" | "error"
result.trace           # adk.trace.Trace of everything; adk.trace.render_html(result.trace)
```

## Roles

Slots: `coordinator`, `worker`, `tester`, `reviewer`, `researcher`. `edit` needs a worker, `research` a researcher,
`review` a reviewer; the others are optional (no coordinator: no plan step; no verifier: only the checks decide).

`Role(prompt, *, name, model, tools, offered, builtin_prompt=False, writable, write_tools, deny, permissions, verdict,
limits, spec, middleware, sandbox, agent_options)`:

- Each role is its own `Agent` (state under `state_dir/<slot>`), with its own `deny` list and permissions.
- **Lean by default**: `offered` defaults to the names of the role's `tools`, so no deepagents built-in (`ls`,
  `read_file`, `write_file`, `task`, `write_todos`, ...) is offered unless listed; `builtin_prompt=False` sends the
  role's prompt alone. See `[surface]` in [spec.md](spec.md).
- **Writes**: the worker may write anywhere its permissions allow; every other role writes nowhere unless `writable`
  says (e.g. a tester: `["/tests/**"]`). `write_tools` names the product's tools that write the file in their
  `file_path` / `path` argument. A product's shell tool is the product's to confine (a read-only mount, for example).
- `model`: a tier or id (from the swarm's `models` dict, or ADK's resolution), or a chat model object.
- `verdict`: the (accept, reject) words. Defaults: tester `PASS` / `FAIL`, reviewer `APPROVE` / `CHANGES`. A verifier's
  reply must end with `VERDICT: <word>`; a missing verdict counts as a fail.
- `spec`: any other `AgentSpec` field (limits, skills, endpoint, exec_output...). `Swarm(agent_options={...})` adds
  `Agent(...)` keywords for every role; `Role(agent_options={...})` for that role only (it wins).

## Who gets the context

`context=find_context` (sync or async, `request -> str`) is the product's context pack (found files, a repository
map). It goes inside `<context>` tags into the first message of the roles that need it; nobody else pays for it:

| Setting | Effect |
|---|---|
| default | the worker (round 1), the researchers, and the reviewer in `review` mode. Not the coordinator, and not the edit verifiers (they get the diff and the checks) |
| `context_roles=["coordinator", "worker", ...]` | exactly these slots (`[]`: nobody). In `edit` mode a listed `tester` / `reviewer` gets it too |
| `plan_context=fn` | `fn(request, context) -> str`, sync or async: what the coordinator gets instead, e.g. a short list of places. Used only when the coordinator is not in `context_roles`. A failing callback is a trace step, not a failed run |

Without either, the coordinator gets only the `brief` of `arun(..., brief=...)`. (0.3.0 gave the coordinator the whole
context; `context_roles=["coordinator", "worker", "researcher", "reviewer"]` gives it back, with the one difference
that a listed reviewer gets the context in `edit` mode too.)

## One sandbox, a view per role

`Swarm(..., sandbox=team_sandbox)` gives the team one sandbox (any `adk.sandbox` backend), and each role its own view
of it (`adk.sandbox.SandboxView`), by `Role(sandbox=...)`:

| `Role.sandbox` | The role's agent gets |
|---|---|
| not set | writable for the worker, read-only for every other role |
| `"writable"` / `"readonly"` | that view of the team's sandbox |
| `"none"` | no sandbox: no `execute` |
| a sandbox object | that sandbox, its own |

A read-only view is a read-only sandbox to ADK: commands run on a read-only mount (for docker the container is recreated
with the mode the command needs; the workspace is a bind mount, nothing is lost), the role's file tools are read-only,
and its `[surface] writable` allow-list does not refuse its `execute`. Views of one sandbox share a gate: commands of one
mode run side by side, a change of mode waits until the running commands of the other mode have finished. A view's
`close()` does nothing; `swarm.close()` stops the team's sandbox. Without `sandbox=`, nothing changes from 0.3.0
(`agent_options={"sandbox": ...}` still gives every role the same one).

## The loop

- Every assignment is a fresh run on a new thread: a verifier sees the change (the diff) and the checks' output,
  never the worker's reasoning.
- Tester and reviewer run in parallel (one trace group per round).
- The round passes only when the worker's run finished, every verifier accepted, and the checks did not fail. Else the
  findings (failed verdicts, failed checks) and the current diff go back to the worker, and nothing else: not the plan,
  not the earlier transcript.
- After `max_rounds` the status is `not_done`, with the findings in `result.findings`. Never `done` when a verdict or a
  check failed, and never `done` when nothing could verify the change.
- A role that crashes is a failed step, not a crashed swarm.
- `parallel_edits=True` lets the coordinator's `PARALLEL:` split (at most `max_parallel` parts) go to parallel workers
  in round 1; off by default, since parallel edits of one tree conflict.

The coordinator splits a question by adding a line `PARALLEL:` and then `- <sub-question>` lines; in `research` mode
each part goes to its own researcher, in parallel.

## Trace

Steps: `task` (root), `context`, `plan`, `assign` per role run (with its `model`, `tool`, `edit` and denied steps
inside), `test` (the checks), `verdict` per verifier, `loop` (with `back_to` = the worker's step), `done` / `error`. The
trace's `status` is the swarm's status; `summary` has `rounds`, `verdicts`, and tokens by role and part. See
[trace.md](trace.md).
