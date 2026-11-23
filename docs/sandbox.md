# Sandbox: where an agent's commands run

An agent with a sandbox gets deepagents' own `execute` tool, and every command it runs goes to that sandbox: a locked
down local container, a central sandbox service, or a host's own backend. Without one, nothing changes.

```toml
permissions = ["sandbox:exec"]          # needed to run any command
workspace = "work"                       # docker mounts this folder at /workspace

[sandbox]
backend = "docker"
image = "python:3.12-slim"               # pulled if missing, never built by ADK
```

```python
from adk import Agent
from adk.sandbox import DockerConfig, DockerSandbox

sandbox = DockerSandbox("coder", "work", DockerConfig(image="python:3.12-slim", memory="2g"))
agent = Agent(name="coder", prompt="...", workspace="work", permissions=["sandbox:exec"], sandbox=sandbox)
agent.run("Run the tests and fix what fails.")
agent.close()                            # stops the container; the next run starts a new one
```

## Tools and permissions

| Tool | Permission | When |
|---|---|---|
| `execute(command, timeout?)` | `sandbox:exec` | always, with a sandbox. deepagents' own tool, run through ADK's permissions, approvals, redaction and telemetry |
| `sandbox_network(reason)` | `net:allow`, and always a person's yes | backends that let the agent switch the network on (docker). The container restarts with network; the workspace is kept |

`approvals = ["sandbox:exec"]` makes every command wait for a person. A timeout the model asks for is capped at
`max_timeout`; with none, `timeout` applies. The model is told where its commands start (the sandbox's `workdir`),
whether the network is on and whether the workspace is read-only. The note names only the tools the agent has
(`[surface] offered`): how file-tool paths map into the sandbox only when it has file tools, nothing about commands when
it has no `execute`.

## The protocol

Any object with these members is a sandbox (`adk.sandbox.Sandbox`):

| Member | What |
|---|---|
| `id` | a stable name (container name, service ref) |
| `readonly`, `network` | the current flags |
| `ensure(readonly=None, network=None)` | start it, or keep the running one; a changed flag may restart it (the workspace is kept) |
| `exec(command, timeout=600, on_output=None) -> ExecResult` | run with a shell in the workspace; output streamed to `on_output`; `code`, `output`, `seconds`, `timed_out`, `truncated` |
| `read_file(path)`, `write_file(path, data)`, `list_files(path)` | the workspace's files; `..` and links refused |
| `close()` | stop and remove it |
| `workdir` (optional) | where commands start, named in the model's note (docker `/workspace`, http the remote workspace) |
| `network_switch` (optional) | `False` when the backend decides network reach itself: no `sandbox_network` tool |

ADK adapts it to deepagents' `SandboxBackendProtocol` (`adk.sandbox.backend`):

* with a [workspace](workspace.md): the file tools work on the folder on the host, commands run in the sandbox that
  mounts it (`SandboxedWorkspace`);
* without one: the file tools use the sandbox's own `read_file` / `write_file` / `list_files` (`RemoteFiles`), with
  the same path rules, `protect` and size caps; `grep` and `glob` run as commands in the sandbox.

## Backend `docker`

`DockerSandbox(name, workspace, DockerConfig(image=...))`. Started on the first command:

* `--cap-drop ALL`, `--security-opt no-new-privileges`, `--init`, `--memory` (swap the same), `--cpus`,
  `--pids-limit`, `/tmp` a small tmpfs, `HOME=/tmp`;
* `--network none` unless `network = true` or a person approved `sandbox_network`;
* the workspace bind-mounted at `/workspace`, read-only with `read_only`; every existing `protect` path mounted
  read-only over itself, so nothing run inside can plant hooks or config;
* named `volumes` (for example `deps = "/workspace/node_modules"`): their mount points are created on the host first,
  because a read-only workspace cannot get them inside;
* each command under `timeout -k 5 <seconds>` inside the container, so a timeout kills the command, not just the
  client; a container that vanished mid-command gives exit code 125 and a fresh one next time;
* one container per name: starting replaces only a container of that name; above `max_containers` ADK sandboxes on the
  machine (label `adk.sandbox=true`) a new one is refused (`SandboxRefused`), never someone else's removed;
* the image is pulled when missing (`pull = false` refuses instead); ADK never builds images.

The CLI is `ADK_DOCKER`, else `docker` on PATH; any Docker-compatible engine works. Files are read and written on the
host through the workspace checks, since the folder is a bind mount.

| `[sandbox]` field | Default |
|---|---|
| `image` | required |
| `name` | `adk-<agent name>` |
| `memory`, `cpus`, `pids` | `1g`, `1`, `256` |
| `network`, `read_only` | `false`, `false` |
| `timeout`, `max_timeout` | 600, 1800 seconds |
| `max_containers` | 3 |
| `user`, `env`, `volumes`, `pull` | none, `{}`, `{}`, `true` |

`env` is plain configuration: anything in it is visible to the agent, so never put a secret there.

## Backend `http`: a central sandbox service

`HttpSandbox(base_url, ref, workspace, key=..., act_as=None)` speaks this REST contract
(`{base_url}/api/v1/sandboxes/{ref}`, `Authorization: Bearer <client key>`):

| Call | ADK uses it for |
|---|---|
| `PUT {ref}` `{workspace, image?, idle_seconds?}` | `ensure`: start or reuse the lease (429 = refused by a limit) |
| `POST {ref}/exec` `{command, cwd, tag}` | `exec`: an NDJSON stream of `started`, `output`, `timeout`, `exit` or `error` lines |
| `POST {ref}/kill` `{tag}` | after a read timeout, kill what that exec started |
| `POST {ref}/touch` | `touch()`: activity without a command |
| `DELETE {ref}` | `close()` (the service keeps the workspace) |
| `GET {ref}/files/list`, `GET`/`PUT {ref}/files/content` | `list_files`, `read_file`, `write_file` |

`act_as` adds a header naming the person the calls are for (default `X-CS-Act-As`), so their own limits and audit
apply. The service decides network reach (`network_switch = False`: no `sandbox_network` tool) and its runtime;
`read_only` here only refuses writes through the file API, so pair it with `deny = ["fs:write"]` when a turn must not
change anything. The key is never in a spec: `key_env` names the environment variable, and the value is added to
redaction when the sandbox is made.

```toml
[sandbox]
backend = "http"
url_env = "SANDBOX_URL"                  # or url = "https://..."
key_env = "SANDBOX_KEY"
act_as_env = "SANDBOX_ACT_AS"            # optional
remote_workspace = "/workspaces/agent-1" # the folder as the service sees it
idle_seconds = 900                       # optional
```

With a `workspace` too, the file tools use that folder on the host (shared storage the service also mounts); without
one, they go through the service's file API.

## Telemetry

| Event | Data |
|---|---|
| `exec.start` | `sandbox`, `timeout_s`; `command` (redacted preview) unless capture is `metadata` |
| `exec.output` | `sandbox`, `text`: redacted output while it runs, at most one event a second (not with `metadata`) |
| `exec.end` | `sandbox`, `status` (`ok`, `timeout`, `error`), `exit_code`, `duration_ms`, `size_chars`, `truncated`; `output_preview` (redacted) unless `metadata` |

The tool's result also goes through ADK's redaction before the model sees it, and `tool.call` / `authz` /
`approval.*` events cover `execute` like any other tool.

## Not here

Ports, previews, tunnels, egress allow-lists and tar transfers of a central service are not part of the protocol; a
host calls the service for those. ADK does not build images, does not keep containers across processes (a new process
replaces a container of the same name), and does not run the sandbox's own hardening checks on a remote service.
