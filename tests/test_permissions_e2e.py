"""The permissions matrix through the real graph: what actually ran, and what the model was told."""

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool

from adk import Identity, PermissionMap, requires
from adk.testing import ScriptedModel, call

PMAP = PermissionMap({"file.read": ["reader", "writer", "admin"], "file.write": ["writer", "admin"]})
SUPER_ADMIN = Identity(id="root", roles=["admin"], permissions=["*"])
READER = Identity(id="reader-1", roles=["reader"])
WRITER = Identity(id="writer-1", roles=["writer"])
HOLDER = {"id": "holder-1", "roles": ["admin"]}
READ_ONLY_AGENT = ["file:read"]
FULL_AGENT = ["file:read", "file:write"]


def run_both(make_agent, recorder, *, permissions, human, holder=HOLDER):
    ran = []

    @tool
    @requires("file:read")
    def read_it() -> str:
        """Read."""
        ran.append("read")
        return "contents"

    @tool
    @requires("file:write")
    def write_it() -> str:
        """Write."""
        ran.append("write")
        return "written"

    model = ScriptedModel(script=[call("read_it"), call("write_it"), "finished"])
    agent = make_agent(model=model, tools=[read_it, write_it], permissions=permissions, permission_map=PMAP,
                       holder=holder, sinks=[recorder])
    return agent.run("go", user=human), ran, model


@pytest.mark.parametrize("name,permissions,human,expected", [
    ("super admin + read-only agent = read only", READ_ONLY_AGENT, SUPER_ADMIN, ["read"]),
    ("read-only human + full agent = read only", FULL_AGENT, READER, ["read"]),
    ("writer + full agent = both", FULL_AGENT, WRITER, ["read", "write"]),
    ("super admin + full agent = both", FULL_AGENT, SUPER_ADMIN, ["read", "write"]),
    ("autonomous: agent AND holder", FULL_AGENT, None, ["read", "write"]),
    ("autonomous read-only agent", READ_ONLY_AGENT, None, ["read"]),
    ("a stranger gets nothing", FULL_AGENT, Identity(id="stranger"), []),
])
def test_matrix(make_agent, recorder, name, permissions, human, expected):
    run, ran, _ = run_both(make_agent, recorder, permissions=permissions, human=human)
    assert run.status == "done", name
    assert ran == expected, name


def test_holder_narrows_too(make_agent, recorder):
    _, ran, _ = run_both(make_agent, recorder, permissions=FULL_AGENT, human=WRITER,
                         holder={"id": "h", "roles": ["reader"]})
    assert ran == ["read"]


def test_autonomous_run_is_limited_by_the_holder(make_agent, recorder):
    _, ran, _ = run_both(make_agent, recorder, permissions=FULL_AGENT, human=None, holder={"id": "h", "roles": ["reader"]})
    assert ran == ["read"]


def test_holder_removed_means_paused(make_agent, recorder):
    agent = make_agent(["x"], permissions=FULL_AGENT, permission_map=PMAP, holder=HOLDER, sinks=[recorder])
    agent.revoke("holder-1")
    run = agent.run("go", user=WRITER)
    assert run.status == "paused" and run.stop_reason == "holder_removed"
    assert recorder.of("run.paused")[0]["data"]["reason"] == "holder_removed"


def test_every_decision_is_telemetry_with_its_reason(make_agent, recorder):
    run_both(make_agent, recorder, permissions=READ_ONLY_AGENT, human=SUPER_ADMIN)
    decisions = {e["data"]["tool"]: e["data"] for e in recorder.of("authz") if e["data"]["tool"]}
    assert decisions["read_it"]["allow"] is True and decisions["read_it"]["reason"] == "granted:file:read"
    assert decisions["write_it"]["allow"] is False and decisions["write_it"]["reason"] == "agent_lacks:file:write"
    assert decisions["write_it"]["subject"] == "agent" and decisions["write_it"]["human"] == "root"
    assert decisions["write_it"]["holder"] == "holder-1"


def test_the_model_is_told_about_a_denial_and_goes_on(make_agent, recorder):
    run, _, model = run_both(make_agent, recorder, permissions=READ_ONLY_AGENT, human=SUPER_ADMIN)
    denied = [m for m in model.prompts[-1] if isinstance(m, ToolMessage) and m.status == "error"]
    assert "Permission denied" in denied[0].content and run.output == "finished"


async def test_capabilities_show_required_and_granted(make_agent):
    @tool
    @requires("file:write")
    def write_it() -> str:
        """Write."""
        return "x"

    agent = make_agent(["x"], tools=[write_it], permissions=READ_ONLY_AGENT, permission_map=PMAP, holder=HOLDER)
    caps = await agent.capabilities(await agent.principal_for(WRITER))
    assert "file:write" in caps["permissions"]["required"]
    assert "file:write" in caps["permissions"]["denied"] and "file:read" in caps["permissions"]["granted"]
    tools = {t["name"]: t for t in caps["tools"]}
    assert tools["write_it"]["source"] == "custom" and tools["write_it"]["requires"] == ["file:write"]
    assert tools["read_file"]["source"] == "builtin" and tools["task"]["source"] == "subagent"
