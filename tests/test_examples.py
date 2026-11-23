"""The examples are real: they load, and run with a scripted model."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from adk import Agent, Identity
from adk.spec import AgentSpec
from adk.testing import ScriptedModel, call

EXAMPLES = Path(__file__).parent.parent / "examples"


def test_minimal_python_is_under_15_lines():
    source = (EXAMPLES / "minimal" / "agent.py").read_text().splitlines()
    assert len(source) < 15


def test_minimal_runs_as_a_script():
    result = subprocess.run([sys.executable, "agent.py"], cwd=EXAMPLES / "minimal", capture_output=True, text=True, timeout=120,
                            env={**os.environ, "ADK_MODEL": "scripted:seven words"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "seven words"


def test_monitoring_is_a_read_only_agent_on_a_schedule(tmp_path):
    spec = AgentSpec.from_toml(EXAMPLES / "monitoring" / "agent.toml")
    assert spec.trigger.every == "15m" and spec.permissions == ["web:read"] and spec.limits.per == "turn"
    agent = Agent.from_file(EXAMPLES / "monitoring" / "agent.toml", state_dir=tmp_path, model=ScriptedModel(script=["all well"]))
    run = agent.run("Check the site now.")
    assert run.status == "done"
    report = [e["data"] for e in agent.events(run.id) if e["type"] == "mcp.attach"][0]
    assert report["ok"] is False and report["server"] == "web"  # nothing listens there: reported, not silent


def test_on_behalf_of_reader_can_only_read(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    module_spec = importlib.util.spec_from_file_location("obo_example", EXAMPLES / "on_behalf_of" / "agent.py")
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    agent = module.agent
    agent.model = ScriptedModel(script=[call("read_report", name="q3"), call("write_report", name="q3", text="new"), "I could only read it."])
    run = agent.run("go", user=Identity(id="dana", roles=["reader"]))
    assert run.status == "done"  # never asked for approval: the write was denied first
    decisions = {e["data"]["tool"]: e["data"] for e in agent.events(run.id) if e["type"] == "authz" and e["data"]["tool"]}
    assert decisions["read_report"]["allow"] and decisions["write_report"]["reason"] == "human_lacks:file:write"


def test_docs_cover_every_setting():
    from adk import spec as s

    text = (EXAMPLES.parent / "docs" / "spec.md").read_text() + (EXAMPLES.parent / "docs" / "auth.md").read_text()
    for model in (s.AgentSpec, s.Limits, s.Trigger, s.McpServer, s.Subagent, s.AuthSpec, s.TelemetrySpec, s.PlanSpec,
                  s.SurfaceSpec, s.Endpoint):
        for field in model.model_fields:
            assert f"`{field}`" in text or f"{field} =" in text, f"{model.__name__}.{field} is not documented"


def test_readme_opens_with_the_short_version():
    readme = (EXAMPLES.parent / "README.md").read_text().splitlines()
    block = readme[readme.index("```bash") + 1:readme.index("```", readme.index("```bash") + 1)]
    assert readme[0] == "# ADK" and len([line for line in block if line.strip()]) <= 10
    assert any(line.startswith("adk run agent.toml") for line in block)
