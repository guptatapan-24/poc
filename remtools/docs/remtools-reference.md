# RemTools — API & Usage Reference

> **What this is.** A complete reference for the `remtools` package: the opt-in,
> heavy/abusable toolkits you can attach to a RemADK agent, with exact
> signatures, the sandbox safety model, and runnable examples.
>
> **Companion docs.** RemADK itself (the framework these toolkits plug into) is
> documented in
> [`../../remadk/docs/remadk-reference.md`](../../remadk/docs/remadk-reference.md).
>
> **The one rule:** nothing is wired by default. An agent gets **only** the
> toolkits you explicitly `allow=[...]`, and the file/exec/search toolkits are
> confined to a sandbox directory.

---

## Table of contents

1. [Install](#1-install)
2. [The contract — `register_remtools`](#2-the-contract--register_remtools)
3. [Safety core — the sandbox](#3-safety-core--the-sandbox)
4. [Toolkit: `codeexec`](#4-toolkit-codeexec)
5. [Toolkit: `files`](#5-toolkit-files)
6. [Toolkit: `search`](#6-toolkit-search)
7. [Toolkit: `docker_runner`](#7-toolkit-docker_runner)
8. [Toolkit: `browser`](#8-toolkit-browser)
9. [Toolkit: `ssh`](#9-toolkit-ssh)
10. [Using a toolkit's tools directly](#10-using-a-toolkits-tools-directly)
11. [Out of scope](#11-out-of-scope)

---

## 1. Install

```bash
cd remtools
uv pip install -e .                  # codeexec / docker_runner / files / search (stdlib only)
uv pip install -e '.[browser]'       # + Playwright browse  (then: playwright install chromium)
uv pip install -e '.[ssh]'           # + paramiko ssh_run
uv pip install -e '.[docker]'        # + docker SDK (the CLI also works without it)
```

`docker_runner` uses the `docker` CLI if present and **falls back to local
sandboxed exec when Docker is absent** — no extra strictly required.

---

## 2. The contract — `register_remtools`

```python
from remadk import Agent
from remtools import register_remtools, available_toolkits

agent = Agent("builder")
register_remtools(agent, allow=["codeexec", "files"], sandbox="/work/project")

available_toolkits()   # ["browser", "codeexec", "docker_runner", "files", "search", "ssh"]
```

### `register_remtools(agent, allow, *, sandbox=None) -> agent`

Attach the allowed toolkits' tools to `agent` (which must expose
`add_tools(tools)` — RemADK `Agent`/`Master` do).

| Parameter | Meaning |
|-----------|---------|
| `agent` | The RemADK agent to extend. |
| `allow` | List of toolkit names. Empty list → no-op. |
| `sandbox` | Folder the file/exec/search toolkits are confined to. Defaults to a per-agent temp dir (`<tmp>/remtools/<agent-slug>`). |

Failure modes (by design):

- Allowing an **unknown** toolkit → `ValueError` (lists the known set).
- Allowing a toolkit whose **extra is missing** (`browser`/`ssh`) → clear
  `ImportError` telling you what to install.

`available_toolkits() -> list[str]` lists the six.

---

## 3. Safety core — the sandbox

Every file/exec/search operation goes through these (`remtools._sandbox`). You
rarely call them directly — the toolkits wrap them — but this is the security
contract.

### `SandboxFS(root)` — escape-proof paths

```python
from remtools._sandbox import SandboxFS
fs = SandboxFS("/work/project")
fs.resolve("sub/file.txt")     # -> /work/project/sub/file.txt
fs.resolve("../escape")        # -> ValueError  (refused BEFORE any file is touched)
```

Resolves every relative path against a fixed `root` and **rejects any `..` or
absolute path that lands outside** — before the filesystem is touched.

### `SandboxCodeExec(root, *, timeout=30)` — no-fail execution

```python
from remtools._sandbox import SandboxCodeExec
ex = SandboxCodeExec("/work/project", timeout=30)
res = ex.run_code("print(1+1)")          # ExecResult
res = ex.run_shell("ls -la")             # ExecResult
res.ok, res.exit_code, res.stdout, res.stderr, res.engine
```

Runs python (`-I` isolated) / shell with the sandbox as cwd under a **no-fail
contract**: a non-zero exit, timeout, or missing interpreter comes back as a
structured `ExecResult`, **never** an exception. `ExecResult(ok, exit_code,
stdout, stderr, engine="codeexec")` with `as_text()`. `docker_available()`
reports whether the Docker CLI is reachable.

---

## 4. Toolkit: `codeexec`

The default execution path. Folder-bound, stdlib only.

```python
register_remtools(agent, allow=["codeexec"], sandbox="/work")
```

| Tool | Signature (agent-facing args) | Effect |
|------|------------------------------|--------|
| `run_code` | `run_code(code: str, language="python")` | Run Python code inside the sandbox dir. |
| `run_shell` | `run_shell(command: str)` | Run a shell command with the sandbox as cwd. |

Factory: `codeexec_tools(sandbox: str, *, timeout=30) -> list[RemTool]` →
`[run_code, run_shell]`.

---

## 5. Toolkit: `files`

Sandbox-confined file I/O. Every path runs through `SandboxFS` — escapes return
an error observation and never touch the real filesystem.

```python
register_remtools(agent, allow=["files"], sandbox="/work")
```

| Tool | Signature | Effect |
|------|-----------|--------|
| `read_file` | `read_file(path: str)` | Read a UTF-8 text file inside the sandbox (capped at 200 000 chars). |
| `write_file` | `write_file(path: str, content: str)` | Write a UTF-8 file inside the sandbox (creates parent dirs). |
| `list_dir` | `list_dir(path: str = ".")` | List a directory inside the sandbox. |

Factory: `files_tools(sandbox: str) -> list[RemTool]` → `[read_file, write_file,
list_dir]`.

---

## 6. Toolkit: `search`

Sandbox-confined, stdlib-only search.

```python
register_remtools(agent, allow=["search"], sandbox="/work")
```

| Tool | Signature | Effect |
|------|-----------|--------|
| `grep` | `grep(pattern: str, glob="*")` | Regex-search text-file contents under the sandbox; returns `path:line: text` hits (≤200). |
| `find_files` | `find_files(glob: str)` | Find files under the sandbox whose path matches a glob. |

Factory: `search_tools(sandbox: str) -> list[RemTool]` → `[grep, find_files]`.

---

## 7. Toolkit: `docker_runner`

Hardened, throwaway-container execution. **Falls back to `codeexec`** when Docker
is absent, so it always works.

```python
register_remtools(agent, allow=["docker_runner"], sandbox="/work")
```

| Tool | Signature | Effect |
|------|-----------|--------|
| `run_in_container` | `run_in_container(code: str, language="python")` | Run Python in an isolated container bound to the sandbox dir. |

When Docker is present: a throwaway container with `--network none
--read-only --cap-drop ALL --security-opt no-new-privileges` + pid/cpu/mem
limits, tmpfs `/tmp`, sandbox bind-mounted at `/work`. When absent: transparently
runs via `SandboxCodeExec` (result tagged `engine=codeexec-fallback`).

Factory: `docker_runner_tools(sandbox: str, *, image="python:3.12-slim") ->
list[RemTool]`. Lower-level: `DockerRunner(sandbox, *, image="python:3.12-slim",
timeout=60, memory="256m", cpus="1.0", pids=128)` with `available()` and
`run(code, language="python") -> ExecResult`.

---

## 8. Toolkit: `browser`

Headless web reading. **Needs the `browser` extra** (Playwright); a clear
`ImportError` with install hint otherwise.

```python
register_remtools(agent, allow=["browser"])     # no sandbox — it's network, not files
```

| Tool | Signature | Effect |
|------|-----------|--------|
| `browse` | `browse(url: str)` | Open a URL headless and return the page's visible text. |

Factory: `browser_tools(*, headless=True, timeout_ms=30_000) -> list[RemTool]`.

---

## 9. Toolkit: `ssh`

Remote command execution over SSH — the most sensitive toolkit. **Off unless
explicitly allowed**, and needs the `ssh` extra (paramiko).

```python
register_remtools(agent, allow=["ssh"])
```

| Tool | Signature | Effect |
|------|-----------|--------|
| `ssh_run` | `ssh_run(host, command, username="", password="", key_filename="", port=22)` | Run a command on a remote host and return its output. |

Factory: `ssh_tools(*, timeout=30) -> list[RemTool]`.

---

## 10. Using a toolkit's tools directly

For deterministic/offline scripts you can invoke registered tools without an LLM
(this is what `examples/remtools_optin.py` does):

```python
import tempfile
from remadk import Agent
from remadk.tools.base import ToolContext
from remtools import register_remtools

agent = Agent("builder", model=object())     # model unused — we call tools directly
register_remtools(agent, allow=["codeexec", "files"], sandbox=tempfile.mkdtemp())
tools = {t.name: t for t in agent.build_registry().all()}

ctx = ToolContext()
print(tools["write_file"].invoke(ctx, {"path": "hi.py", "content": "print('hi')"}).content)
print(tools["run_code"].invoke(ctx, {"code": "exec(open('hi.py').read())"}).content)

# an escape attempt is refused and never lands on disk:
print(tools["write_file"].invoke(ctx, {"path": "../escape.txt", "content": "nope"}).content)
```

Each tool is a `RemTool`: `tool.invoke(ctx, args_dict) -> ToolResult`
(`.ok`, `.content`, `.meta`).

---

## 11. Out of scope

Explicitly **not** provided: anti-detection/stealth browsing, CAPTCHA/2FA
bypass. The toolkits are for authorized automation in a sandbox, not evasion.

---

*Function-level companion to RemADK's
[`remadk-reference.md`](../../remadk/docs/remadk-reference.md). Code wins on any
disagreement.*
