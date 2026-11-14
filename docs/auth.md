# Authentication and authorization

## What is guaranteed, and what is not

ADK enforces **every tool call**, of every source, in the main agent and all sub-agents. It cannot do more than that.

Custom code inside the agent's process can reach whatever that process can reach. A tool that reads the disk, opens a
socket, or imports a client talks to the world without asking `PermissionMap`, except as far as the tool itself is
declared. So:

- **Guaranteed:** a tool call that the permissions do not allow does not run, and the decision is recorded.
- **Not guaranteed:** what the code of an allowed tool does, or what any other code in the process does.
- Review custom code before deployment, and limit the process itself: its network, its credentials, its files.

## Modes

```toml
[auth]
mode = "none"    # or "oidc", or "token"
```

### `none`

Development only. The ADK refuses to start with it when `ADK_ENV=production`, and that check runs when the `Agent` is
constructed, so it cannot be skipped by a code path.

### `oidc`

Any standards-based issuer. Discovery is checked (`issuer` must match), keys come from its JWKS, and only asymmetric
algorithms are accepted, so `none` and `HS*` can never pass. `iss`, `aud`, `exp` and `sub` are required. Under
`ADK_ENV=production` the issuer must be https.

```toml
[auth]
mode = "oidc"
issuer = "https://issuer.example"
audience = "agents"
client_id = "my-agent"
client_secret_env = "AGENT_CLIENT_SECRET"   # for the agent's own client_credentials token
scope = "..."                                # optional
roles_claim = "roles"
permissions_claim = "permissions"            # a list, or a space-separated string such as "scope"
```

| Token | Means |
|---|---|
| `sub` = human, `act.sub` = `client_id` (RFC 8693) | The agent acts for that human. A nested `act` is earlier actors; only the outermost counts. Any other `act.sub` is rejected |
| `sub` = `client_id` | The agent itself: autonomous |
| `sub` = anyone else, no `act` | That person calling directly |

The agent's client_credentials token is available as `await agent.authenticator.client_token()`, cached until a minute
before it expires, and is sent to MCP servers with `use_agent_token = true`.

### `token`

A JWT issued by the host for a run. This is the way to embed ADK in a platform, and this format is stable.

```toml
[auth]
mode = "token"
secret_env = "ADK_RUN_TOKEN_SECRET"   # HS256, 32 bytes or more; or jwks_url = "https://host/jwks"
# invoke_permission = "agent:use"      # optional, in any mode: a human needs this to start or use runs
audience = "agents"                    # optional: then `aud` is required
```

| Claim | |
|---|---|
| `agent` | Required. Must equal the spec's `name` |
| `exp` | Required |
| `sub` | The human. Absent: autonomous, or the host's own service identity |
| `roles`, `permissions` | The human's. Claim names come from `roles_claim`, `permissions_claim` |
| `holder` | An id, or `{id, roles, permissions, denied}`. Optional if the spec has `[holder]`; a different id is rejected |
| `aud` | Required if the spec sets `audience` |

Keep lifetimes short. When a human's token expires during a run, the run pauses with `human_token_expired`. The host
continues it with `POST /runs/{id}/resume` and a fresh token for the same person, so renewal stays in the host's hands.

Once auth is on, every run needs a holder.

## Principal

```python
Principal(agent=Identity(...), human=Identity(...) or None, holder=Identity(...) or None, delegation="act")
```

## Effective permission

**agent AND human AND holder. Deny wins.** With no human, the run is autonomous: agent AND holder.

| Situation | Result |
|---|---|
| Super admin + read-only agent | Read only. There is no superuser concept: `*` on the human does not widen the agent |
| Read-only human + full agent | Read only |
| Writer + full agent + read-only holder | Read only: a holder passes on only what they hold |
| Anyone's `denied` matches | Denied, whatever anyone else grants |
| Holder removed | The run pauses and calls `on_pause` |

The agent's permissions are the spec's `permissions`, nothing else: a map's roles never widen them.

## `PermissionMap`

```python
PermissionMap(
    {"file.read": ["reader", "writer"], "file.write": ["writer"]},   # a permission, and the roles that grant it
    tools={"files_read": "file:read"},                               # what a tool requires
    allowances={"alice": ["report:write"]},                          # direct grants to one identity
)
```

Or in the spec, as `[permission_map]` with `roles`, `tools` and `allowances`.

`file.read` and `file:read` are the same permission. Grants may use patterns: `file:*`, `*`.

A tool's requirement comes from, together: `@requires`, the map's `tools`, the MCP server's `permission`. A tool named
like a map key (`file.read`) requires that permission.

**Once a map is set, a tool with no declared requirement is denied.** Without a map, only explicit `@requires` and MCP
`permission` are enforced. With a map, deepagents' own tools need these:

| Tool | Requires |
|---|---|
| `ls`, `read_file`, `glob`, `grep` | `fs:read` |
| `write_file`, `edit_file` | `fs:write` |
| `execute` | `shell:execute` |
| `task` | nothing: it only dispatches, and every call inside the sub-agent is enforced |

Identities' own `permissions`, from a token or the spec, count too, without a map.

## `@requires`

```python
@requires("file:write")                   # all listed permissions are needed
def save(path: str, text: str) -> str: ...
```

Works on a function or a tool, either side of `@tool`.

## Approvals

`approvals` lists permissions or tool names. A matching tool call pauses the thread with a LangGraph interrupt, after the
permission check, so nobody is asked about a call that would be refused. Permissions are checked again when the answer
comes back: a holder removed during the wait still pauses the run.

A person allowed to answer is the run's human or holder, or a service token.

## A host answering remotely

`PolicyDecider` is in [api.md](api.md). Holder removal has two routes: `agent.revoke(id)` in process, or `pause=True`
from the decider.

## Telemetry

Every decision is an `authz` event with `allow`, `reason`, `subject`, `permission`, `tool`, `human`, `holder`. Reasons
include `granted:<p>`, `agent_lacks:<p>`, `human_lacks:<p>`, `holder_lacks:<p>`, `<party>_denied:<p>`, `undeclared_tool`,
`no_requirement`, `holder_removed`, `human_token_expired`, `decider_error:<type>`.
