"""The run trace: recorded by the runner and middleware with no product code, redacted, versioned, rendered."""

import json

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from adk import PermissionMap
from adk.redaction import clear_extras
from adk.telemetry import prompt_parts, scale_parts, usage_of
from adk.testing import call
from adk.trace import KINDS, Trace, render_html, schema


@tool
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@tool
def leak() -> str:
    """Returns something with a secret in it."""
    return "the key is sk-ant-abcdefghijklmnop0123456789"


def kinds(trace):
    return [(s.kind, s.status) for s in trace.steps]


def validate(data):
    """A small check of the JSON Schema's required keys and enums (no jsonschema dependency)."""
    sc = schema()
    assert set(sc["required"]) <= set(data)
    step_def = sc["$defs"]["step"]
    for step in data["steps"]:
        assert set(step_def["required"]) <= set(step), step
        assert step["kind"] in step_def["properties"]["kind"]["enum"]
        assert step["status"] in sc["$defs"]["status"]["enum"]
    assert data["schema"] == "adk.trace" and data["version"] == 1


def test_a_run_records_its_own_trace(make_agent):
    agent = make_agent([call("add", a=1, b=2), "three"], tools=[add])
    run = agent.run("add one and two")
    trace = agent.trace(run.id)
    assert trace is not None and trace.status == "done"
    got = kinds(trace)
    assert got[0] == ("task", "ok")
    assert ("model", "ok") in got and ("tool", "ok") in got and got[-1] == ("done", "done")
    tool_step = next(s for s in trace.steps if s.kind == "tool")
    assert tool_step.data["tool"] == "add" and tool_step.data["args"] == {"a": 1, "b": 2} and tool_step.data["result"] == "3"
    model = [s for s in trace.steps if s.kind == "model"]
    assert len(model) == 2 and all(s.tokens["in"] > 0 for s in model)
    assert sum(model[0].parts.values()) == model[0].tokens["in"]  # parts add up to the real input
    assert model[0].data["tool_calls"][0]["tool"] == "add"
    validate(trace.to_dict())
    # on disk, read back after the process is gone
    again = Trace.load(agent.runner.trace_path(run.id))
    assert kinds(again) == got and again.status == "done"


def test_the_trace_is_redacted(make_agent):
    agent = make_agent([call("leak"), "done"], tools=[leak])
    run = agent.run("my token=supersecretvalue123 please")
    text = agent.trace(run.id).to_json()
    assert "sk-ant-abcdefghijklmnop" not in text and "supersecretvalue123" not in text and "[REDACTED]" in text


def test_extra_secret_values_at_run_start(make_agent):
    try:
        agent = make_agent(["the value is plain-looking-value-42"])
        run = agent.run("go", secrets=["plain-looking-value-42"])
        assert "plain-looking-value-42" not in agent.trace(run.id).to_json()
        assert "plain-looking-value-42" not in json.dumps(agent.events(run.id))
    finally:
        clear_extras()


def test_denied_and_edit_steps(make_agent):
    pmap = PermissionMap({}, tools={"add": "math:add"})
    agent = make_agent([call("add", a=1, b=1), call("write_file", file_path="/a.txt", content="x"), "ok"], tools=[add],
                       permissions=["fs:write"], permission_map=pmap)
    run = agent.run("go")
    trace = agent.trace(run.id)
    denied = next(s for s in trace.steps if s.status == "denied")
    assert denied.data["tool"] == "add" and "math:add" in denied.data["reason"]
    edit = next(s for s in trace.steps if s.kind == "edit")
    assert edit.data["files"] == ["/a.txt"] and edit.status == "ok"


def test_a_host_trace_collects_many_runs(make_agent, tmp_path):
    trace = Trace("a bigger task", labels={"kind": "demo"})
    a = make_agent(["first", "second"], name="one")
    step = trace.open("assign", "worker", "first part")
    run = a.run("part one", trace=trace, trace_step=step, trace_role="worker")
    trace.close(step)
    run2 = a.run("part two", trace=trace, trace_role="checker")
    assert a.trace(run.id) is None  # recorded into the host's trace, not one of its own
    models = [s for s in trace.steps if s.kind == "model"]
    assert [m.role for m in models] == ["worker", "checker"]
    opened = [s for s in trace.steps if s.kind == "assign"]
    assert len(opened) == 2 and opened[1].data["run_id"] == run2.id and opened[1].status == "ok"
    assert trace.status == "running"  # the host's trace: the host finishes it


def test_plan_first_is_a_step(make_agent):
    plan = json.dumps({"needs_plan": True, "title": "Two steps", "steps": ["look", "answer"], "risks": []})
    agent = make_agent([plan, "answered"], plan={"enabled": True})
    run = agent.run("do a thing")
    step = next(s for s in agent.trace(run.id).steps if s.kind == "plan")
    assert step.data["steps"] == ["look", "answer"] and step.title == "Two steps"


def test_kinds_and_statuses_are_checked():
    trace = Trace("x")
    with pytest.raises(ValueError):
        trace.open("nonsense", "r", "t")
    sid = trace.open("tool", "r", "t")
    with pytest.raises(ValueError):
        trace.close(sid, status="great")
    with pytest.raises(KeyError):
        trace.open("tool", "r", "t", parent="s99")
    assert set(KINDS) == set(schema()["$defs"]["step"]["properties"]["kind"]["enum"])


def test_first_format_traces_are_read():
    legacy = {"version": 1, "run_id": "r1", "workspace": "w", "mode": "edit", "engine": "swarm", "request": "fix",
              "started": 1.0, "ended": 9.0, "summary": {},
              "steps": [{"id": "s1", "parent": None, "role": "person", "kind": "request", "title": "Task", "start": 1.0,
                         "end": 9.0, "status": "ok", "group": None, "tokens": {"in": 0, "out": 0, "cached": 0}, "data": {}},
                        {"id": "s2", "parent": "s1", "role": "coder", "kind": "agent", "title": "Code", "start": 2.0,
                         "end": 3.0, "status": "ok", "group": None, "tokens": {"in": 0, "out": 0, "cached": 0}, "data": {}},
                        {"id": "s3", "parent": "s1", "role": "coordinator", "kind": "loopback", "title": "back",
                         "start": 4.0, "end": 4.0, "status": "changes", "group": None,
                         "tokens": {"in": 0, "out": 0, "cached": 0}, "data": {"back_to": "s2"}},
                        {"id": "s4", "parent": "s1", "role": "coordinator", "kind": "done", "title": "NOT DONE",
                         "start": 5.0, "end": 5.0, "status": "not_done", "group": None,
                         "tokens": {"in": 0, "out": 0, "cached": 0}, "data": {}}]}
    trace = Trace.from_dict(legacy)
    assert [s.kind for s in trace.steps] == ["task", "assign", "loop", "done"]
    assert trace.status == "not_done" and trace.labels == {"workspace": "w", "mode": "edit", "engine": "swarm"}
    validate(trace.to_dict())
    assert trace.open("tool", "x", "y") == "s5"


def test_html_is_standalone_deterministic_and_redacted(make_agent):
    agent = make_agent([call("add", a=1, b=2), "three"], tools=[add])
    run = agent.run("add")
    data = agent.trace(run.id).to_dict()
    data["request"] = "the key sk-ant-abcdefghijklmnop0123456789 and </script><b>x</b>"
    page = render_html(data)
    assert page == render_html(json.loads(json.dumps(data)))  # byte-identical
    assert "sk-ant-abcdefghijklmnop" not in page
    embedded = page.split('id="trace">', 1)[1].split("</script>", 1)[0]
    assert "<b>" not in embedded and "\\u003c/script" in embedded
    assert "http://" not in page.replace('http://www.w3.org/2000/svg', '') and "https://" not in page
    assert page.startswith("<!doctype html>") and 'class="node' in page and "prefers-color-scheme: dark" in page


def test_token_parts_and_cache_hits():
    from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

    msgs = [SystemMessage(content="s" * 400), HumanMessage(content="task " + "<context>" + "c" * 380 + "</context>"),
            AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "1", "type": "tool_call"}]),
            ToolMessage(content="o" * 800, tool_call_id="1")]
    chars = prompt_parts(msgs, None)
    assert chars["system"] == 400 and chars["context"] == 399 and chars["task"] == 5 and chars["tool_outputs"] == 800
    scaled = scale_parts(chars, 1000)
    assert sum(scaled.values()) == 1000
    m = AIMessage(content="x", usage_metadata={"input_tokens": 100, "output_tokens": 5, "total_tokens": 105},
                  response_metadata={"token_usage": {"prompt_cache_hit_tokens": 64}})
    assert usage_of(m)["cache_read_tokens"] == 64
    m2 = AIMessage(content="x", response_metadata={"token_usage": {"prompt_tokens": 50, "completion_tokens": 2,
                                                                     "prompt_tokens_details": {"cached_tokens": 32}}})
    assert usage_of(m2) == {"input_tokens": 50, "output_tokens": 2, "cache_read_tokens": 32, "cache_write_tokens": 0}


def test_model_text_events(make_agent, recorder):
    make_agent(["visible words"], sinks=[recorder], telemetry={"model_text": True}).run("go")
    texts = recorder.of("model.text")
    assert texts and texts[-1]["data"]["text"] == "visible words" and texts[-1]["data"]["delta"] is False


@tool
def publish(text: str) -> str:
    """Publish a text."""
    return "published"


def test_full_approval_args(make_agent):
    long = "y" * 900 + " password=hunter2hunter2"
    agent = make_agent([call("publish", text=long), "ok"], tools=[publish], approvals=["publish"])
    run = agent.run("go")
    assert run.status == "waiting_approval"
    item = run.approvals[0]
    assert len(item.args_preview) < 400 and item.args["text"].startswith("y" * 900)  # the preview is cut, args are not
    assert "hunter2hunter2" not in json.dumps(item.args)  # but redacted
