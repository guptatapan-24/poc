# RemTools

Optional, **opt-in** heavy/abusable toolkits for [RemADK](../remadk) agents.
Nothing is wired by default — each agent gets only the toolkits you explicitly
allow, and the file/exec toolkits are confined to a sandbox directory.

## Install

```bash
cd remtools
uv pip install -e .                  # codeexec / docker_runner / files (stdlib only)
uv pip install -e '.[browser]'       # + Playwright browse  (then: playwright install chromium)
uv pip install -e '.[ssh]'           # + paramiko ssh_run
```

`docker_runner` uses the `docker` CLI if present; no extra needed (it falls back
to local sandboxed exec when Docker is absent).

## Usage

```python
from remadk import Agent
from remtools import register_remtools

agent = Agent("builder", ...)
register_remtools(agent, allow=["codeexec", "files"], sandbox="/work/project")
```

- Allowing an **unknown** toolkit → `ValueError`.
- Allowing a toolkit whose **extra is missing** → clear `ImportError` (what to install).
- `available_toolkits()` lists the five.

## Toolkits

| Toolkit | Tools | Isolation |
|---------|-------|-----------|
| `codeexec` | `run_code`, `run_shell` | folder-bound (sandbox cwd); **no-fail** structured results |
| `docker_runner` | `run_in_container` | hardened container (no-net, ro-root, cap-drop, pid/cpu/mem limits); falls back to `codeexec` |
| `files` | `read_file`, `write_file`, `list_dir` | every path through `SandboxFS` — escapes refused |
| `browser` | `browse` | Playwright headless (needs `[browser]` extra) |
| `ssh` | `ssh_run` | paramiko (needs `[ssh]` extra; **off unless allowed**) |

**Safety core:** `SandboxFS` resolves every path against a fixed root and rejects
any `..`/absolute escape *before* a file is touched. `SandboxCodeExec` runs python
(`-I` isolated) / shell with the sandbox as cwd; a non-zero exit, timeout, or
missing interpreter comes back as a structured result, never an exception.

**Explicitly out of scope:** anti-detection/stealth browsing, CAPTCHA/2FA bypass.

## Demo & test

```bash
uv run python ../remadk/examples/remtools_optin.py   # sandboxed write + run + blocked escape
uv run --extra dev pytest                            # offline; no Docker / network needed
```
