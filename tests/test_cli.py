"""One file, no Python: `adk new`, `adk run`, `adk serve`, as real processes, offline."""

import importlib.metadata
import json
import os
import socket
import subprocess
import sys
import time

import httpx
import pytest

from adk import Agent
from adk.cli import STARTER
from adk.testing import ScriptedModel

TIMEOUT = 120


def adk(*args, cwd, env=None, input=None):
    full = {**os.environ, "ADK_MODEL": "scripted:hello from the agent", "PYTHONIOENCODING": "utf-8", **(env or {})}
    return subprocess.run([sys.executable, "-m", "adk", *args], cwd=cwd, env=full, capture_output=True, text=True, timeout=TIMEOUT, input=input)


def test_the_console_script_is_declared():
    scripts = {e.name: e.value for e in importlib.metadata.entry_points(group="console_scripts")}
    assert scripts["adk"] == "adk.cli:main"


def test_new_then_run_with_no_python_written(tmp_path):
    made = adk("new", "my-agent", cwd=tmp_path)
    assert made.returncode == 0 and (tmp_path / "agent.toml").exists()
    ran = adk("run", "agent.toml", "say", "hello", cwd=tmp_path)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "hello from the agent"


def test_new_refuses_to_overwrite_and_checks_the_name(tmp_path):
    (tmp_path / "agent.toml").write_text("mine")
    refused = adk("new", "x", cwd=tmp_path)
    assert refused.returncode == 1 and "already exists" in refused.stderr
    assert (tmp_path / "agent.toml").read_text() == "mine"
    bad = adk("new", "bad name!", "-o", "other.toml", cwd=tmp_path)
    assert bad.returncode == 1 and "name" in bad.stderr and "Traceback" not in bad.stderr


def test_every_commented_line_in_the_starter_is_valid_when_uncommented(tmp_path):
    uncommented = "\n".join(line[2:] if line.startswith("# ") and "=" in line or line.startswith("# [") else line
                            for line in STARTER.format(name="x").splitlines())
    path = tmp_path / "agent.toml"
    path.write_text(uncommented.replace('every = "15m"                  # or: cron = "0 9 * * 1-5"', 'every = "15m"'))
    checked = adk("check", "agent.toml", cwd=tmp_path)
    assert checked.returncode == 0, checked.stderr


def test_run_reads_stdin(tmp_path):
    (tmp_path / "agent.toml").write_text('name = "a"\nprompt = "p"\n')
    assert adk("run", "agent.toml", cwd=tmp_path, input="from a pipe").returncode == 0


def test_errors_are_plain_and_name_the_line(tmp_path):
    (tmp_path / "agent.toml").write_text('name = "a"\nprompt = "p"\n[limits]\nmax_stepz = 3\n')
    result = adk("run", "agent.toml", cwd=tmp_path)
    assert result.returncode == 1 and "Traceback" not in result.stderr
    assert "line 4" in result.stderr and "limits.max_stepz" in result.stderr and "spelling" in result.stderr


def test_missing_file_and_missing_key_are_plain(tmp_path):
    result = adk("run", "nope.toml", cwd=tmp_path)
    assert "adk new" in result.stderr and "Traceback" not in result.stderr
    (tmp_path / "agent.toml").write_text('name = "a"\nprompt = "p"\n')
    env = {"ADK_MODEL": "", "ADK_MODEL_MID": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}
    result = adk("run", "agent.toml", cwd=tmp_path, env=env)
    assert result.returncode == 1 and "No model is configured" in result.stderr and "Traceback" not in result.stderr


def test_production_refuses_auth_none_from_the_cli(tmp_path):
    (tmp_path / "agent.toml").write_text('name = "a"\nprompt = "p"\n')
    for command in ("run", "serve"):
        result = adk(command, "agent.toml", cwd=tmp_path, env={"ADK_ENV": "production"})
        assert result.returncode == 1 and "does not allow" in result.stderr and "Traceback" not in result.stderr


def test_schema_and_check(tmp_path):
    schema = adk("schema", cwd=tmp_path)
    assert json.loads(schema.stdout)["required"] == ["name", "prompt"]
    (tmp_path / "agent.toml").write_text('name = "a"\nprompt = "p"\n')
    assert "is valid" in adk("check", "agent.toml", cwd=tmp_path).stdout


def test_approval_from_the_command_line(tmp_path):
    (tmp_path / "agent.toml").write_text('name = "a"\nprompt = "p"\napprovals = ["write_file"]\n')
    script = """
import json, sys
from adk.testing import ScriptedModel, call
from adk import Agent
agent = Agent.from_file("agent.toml", model=ScriptedModel(script=[call("write_file", "c1", file_path="/n.txt", content="x"), "after"]))
run = agent.run("go")
print(run.id, run.status)
"""
    first = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=TIMEOUT, env={**os.environ})
    run_id, status = first.stdout.split()
    assert status == "waiting_approval", first.stderr
    # the CLI answers it in another process. Its model comes from the env; the script is at the same position.
    answered = adk("approve", "agent.toml", run_id, "c1", cwd=tmp_path, env={"ADK_MODEL": "scripted:x|after"})
    assert answered.returncode == 0, answered.stderr
    assert answered.stdout.strip() == "after"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_serve_a_single_file_for_real(tmp_path):
    (tmp_path / "agent.toml").write_text('name = "served"\nprompt = "p"\ndescription = "Serves."\n')
    port = _free_port()
    env = {**os.environ, "ADK_MODEL": "scripted:served reply"}
    process = subprocess.Popen([sys.executable, "-m", "adk", "serve", "agent.toml", "--port", str(port), "--log-level", "warning"],
                               cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):
            try:
                if httpx.get(base + "/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise AssertionError("server did not start")
        assert httpx.get(base + "/.well-known/agent-card.json").json()["name"] == "served"
        run_id = httpx.post(base + "/runs", json={"input": "hi"}).json()["id"]
        with httpx.stream("GET", f"{base}/runs/{run_id}/events", timeout=30) as stream:  # real streaming
            kinds = [line.split(": ", 1)[1] for line in stream.iter_lines() if line.startswith("event: ")]
        assert kinds[0] == "run.start" and kinds[-1] == "run.end" and "model.call" in kinds
        assert httpx.get(f"{base}/runs/{run_id}").json()["output"] == "served reply"
    finally:
        process.terminate()
        process.wait(timeout=30)


def test_a_single_python_file_with_only_name_and_prompt(tmp_path):
    script = 'from adk import Agent\nprint(Agent(name="solo", prompt="Be brief.").run("hi").output)\n'
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=TIMEOUT,
                            env={**os.environ, "ADK_MODEL": "scripted:one file"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "one file"
    assert (tmp_path / ".adk" / "solo").is_dir()


def test_python_validation_error_is_plain():
    from adk import ConfigError

    with pytest.raises(ConfigError, match="`prompt` is required"):
        Agent(name="x")
    with pytest.raises(ConfigError, match="not a setting"):
        Agent(name="x", prompt="p", limit={"max_steps": 1})


def test_defaults_are_safe(tmp_path):
    agent = Agent(name="x", prompt="p", state_dir=tmp_path, model=ScriptedModel())
    spec = agent.spec
    assert spec.auth.mode == "none" and spec.telemetry.capture == "preview"
    assert spec.limits.max_steps == 200 and spec.limits.max_seconds == 3600
    assert spec.permissions == [] and spec.trigger.every is None and not spec.trigger.webhook
