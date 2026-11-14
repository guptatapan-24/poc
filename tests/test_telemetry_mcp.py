"""What a run reports, in every sink, and MCP attach through a real local stdio server."""

import json
import sys
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from adk import OtelSink, PermissionMap, TelemetrySink
from adk.redaction import redact_text
from adk.telemetry import Telemetry, context_breakdown
from adk.testing import ScriptedModel, call

SERVER = str(Path(__file__).parent / "fake_mcp_server.py")
PRICED = {"scripted": {"input": 1.0, "output": 2.0, "cache_read": 0.1}}


@tool
def add(a: int, b: int) -> int:
    """Add."""
    return a + b


def test_run_events_from_start_to_end(make_agent, recorder):
    model = ScriptedModel(script=[call("add", a=1, b=2), "ok"], usage={
        "input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100, "input_token_details": {"cache_read": 400}})
    run = make_agent(model=model, tools=[add], sinks=[recorder], pricing=PRICED).run("go")
    kinds = [e["type"] for e in recorder.events]
    assert kinds[0] == "run.start" and kinds[-1] == "run.end"
    call_event = recorder.of("model.call")[0]["data"]
    assert call_event["model"] == "scripted" and call_event["input_tokens"] == 1000 and call_event["cache_read_tokens"] == 400
    assert call_event["latency_ms"] >= 0
    # 600 fresh at $1, 400 cached at $0.10, 100 out at $2, per million
    assert call_event["cost_usd"] == pytest.approx((600 + 40 + 200) / 1e6)
    assert run.spend_usd == pytest.approx(2 * (600 + 40 + 200) / 1e6) and run.tokens_in == 2000
    end = recorder.of("run.end")[0]["data"]
    assert end["status"] == "done" and end["steps"] == 2
    tool_event = recorder.of("tool.call")[0]["data"]
    assert tool_event["tool"] == "add" and tool_event["source"] == "custom" and tool_event["size_chars"] == 1
    assert tool_event["args_preview"] == '{"a": 1, "b": 2}' and tool_event["output_preview"] == "3"


def test_seq_is_ordered_and_jsonl_sink_writes(make_agent, tmp_path):
    agent = make_agent(["ok"], telemetry={"jsonl": "out/events.jsonl"})
    run = agent.run("go")
    lines = [json.loads(line) for line in (tmp_path / "out" / "events.jsonl").read_text().splitlines()]
    assert [e["seq"] for e in lines] == list(range(1, len(lines) + 1))
    assert {"seq", "ts", "run_id", "agent", "type", "data"} == set(lines[0]) and lines[0]["run_id"] == run.id


def test_context_breakdown_uses_the_final_prompt(make_agent, recorder):
    model = ScriptedModel(script=[call("add", a=1, b=2), "ok"], usage={"input_tokens": 77, "output_tokens": 1, "total_tokens": 78})
    make_agent(model=model, tools=[add], sinks=[recorder]).run("go")
    data = recorder.of("model.call")[0]["data"]
    context = data["context"]
    assert context["estimated"] is True and "chars" in context["method"]
    assert set(context["tokens"]) == {"system_prompt", "skills", "memory", "tool_schemas", "messages"}
    assert context["tokens"]["tool_schemas"] > 10 and context["tokens"]["system_prompt"] > 0
    assert data["input_tokens"] == 77  # the provider's total is reported as is, apart from the estimate


def test_breakdown_splits_skills_and_memory():
    from langchain_core.messages import HumanMessage, SystemMessage

    system = "base\n\n## Skills System\n" + "s" * 400 + "\n<agent_memory>" + "m" * 800 + "</agent_memory>"
    tokens = context_breakdown([SystemMessage(content=system), HumanMessage(content="h" * 40)], None)["tokens"]
    assert tokens["messages"] == 10 and tokens["memory"] > 190 and tokens["skills"] > 90 and tokens["system_prompt"] < 5


def test_prompts_are_not_captured_by_default(make_agent, recorder):
    make_agent(["reply text"], sinks=[recorder], prompt="a very private prompt").run("private question")
    text = json.dumps(recorder.events)
    assert "a very private prompt" not in text and "private question" not in text and "reply text" not in text


def test_metadata_mode_drops_previews(make_agent, recorder):
    model = ScriptedModel(script=[call("add", a=1, b=2), "ok"])
    make_agent(model=model, tools=[add], sinks=[recorder], telemetry={"capture": "metadata"}).run("go")
    data = recorder.of("tool.call")[0]["data"]
    assert "args_preview" not in data and "output_preview" not in data and data["size_chars"] == 1


def test_full_capture_is_permission_gated(make_agent, recorder):
    agent = make_agent(["reply"], sinks=[recorder], prompt="secret prompt", telemetry={"capture": "full"})
    agent.run("hello")
    assert recorder.of("telemetry.capture_refused") and "secret prompt" not in json.dumps(recorder.events)

    recorder.events.clear()
    agent = make_agent(["reply"], sinks=[recorder], prompt="visible prompt", telemetry={"capture": "full"},
                       permissions=["telemetry:capture_full"])
    agent.run("hello sk-ant-abcdefghijklmnopqrstuvwxyz")
    data = recorder.of("model.call")[0]["data"]
    assert any("visible prompt" in m["content"] for m in data["prompt"]) and data["completion"] == "reply"
    assert "sk-ant" not in json.dumps(recorder.events)  # full capture is still redacted


def test_compaction_is_reported_and_its_cost_counted(make_agent, recorder):
    model = ScriptedModel(script=[call("big", f"c{i}", n=i) for i in range(6)] + ["done"], profile={"max_input_tokens": 3000})

    @tool
    def big(n: int) -> str:
        """Big."""
        return f"{n} " + "word " * 500

    run = make_agent(model=model, tools=[big], sinks=[recorder]).run("go")
    assert run.status == "done"
    assert recorder.of("compaction")
    purposes = {e["data"].get("purpose") for e in recorder.of("model.call")}
    assert "summarization" in purposes  # the summarizer's own call is seen and counted


def test_a_broken_sink_never_breaks_a_run(make_agent):
    class Broken:
        def emit(self, event):
            raise RuntimeError("sink down")

    assert isinstance(Broken(), TelemetrySink)
    assert make_agent(["ok"], sinks=[Broken()]).run("go").status == "done"


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    sink = OtelSink()
    sink.tracer = provider.get_tracer("adk")
    return sink, exporter


def test_otel_gen_ai_attributes(make_agent, spans):
    sink, exporter = spans
    model = ScriptedModel(script=[call("add", a=1, b=2), "ok"], usage={
        "input_tokens": 10, "output_tokens": 2, "total_tokens": 12, "input_token_details": {"cache_read": 3}})
    agent = make_agent(model=model, tools=[add], sinks=[sink], telemetry={"otel": False})
    agent.run("go")
    by_name = {s.name: s for s in exporter.get_finished_spans()}
    chat = by_name["chat scripted"].attributes
    assert chat["gen_ai.operation.name"] == "chat" and chat["gen_ai.request.model"] == "scripted"
    assert chat["gen_ai.usage.input_tokens"] == 10 and chat["gen_ai.usage.output_tokens"] == 2
    assert chat["gen_ai.usage.cache_read.input_tokens"] == 3 and chat["gen_ai.agent.name"] == "tester"
    tool_span = by_name["execute_tool add"].attributes
    assert tool_span["gen_ai.tool.name"] == "add" and tool_span["gen_ai.operation.name"] == "execute_tool"
    assert tool_span["gen_ai.tool.call.id"] == "call_add"
    assert by_name["invoke_agent tester"].attributes["gen_ai.operation.name"] == "invoke_agent"
    assert "adk.authz" in by_name


def test_redaction_shapes(monkeypatch):
    monkeypatch.setenv("MY_API_KEY", "plain-looking-value")
    text = ("sk-ant-abcdefghijklmnopqrstuvwxyz ghp_abcdefghijklmnopqrstuvwxyz1234 Bearer abcdefghijklmnopqrstuvwx "
            "postgres://u:hunter2@db/x password=hunter2 eyJhbGciOiJI.eyJzdWIiOiIx.abcdefghijkl plain-looking-value")
    out = redact_text(text)
    for secret in ("sk-ant", "ghp_", "abcdefghijklmnopqrstuvwx", "hunter2", "eyJ", "plain-looking-value"):
        assert secret not in out


def test_telemetry_redacts_everything_it_is_given():
    seen = []

    class Sink:
        def emit(self, event):
            seen.append(event)

    Telemetry("r", "a", [Sink()]).emit("x", nested={"list": ["sk-ant-abcdefghijklmnopqrstuvwxyz"]})
    assert "sk-ant" not in json.dumps(seen)


# ---- MCP -------------------------------------------------------------------------------------------------------
def stdio_server(**extra):
    return {"name": "files", "command": sys.executable, "args": [SERVER], **extra}


def test_mcp_tools_attach_and_are_called_with_their_source(make_agent, recorder):
    model = ScriptedModel(script=[call("files_read", path="/a"), "ok"])
    run = make_agent(model=model, mcp=[stdio_server()], sinks=[recorder]).run("go")
    assert run.status == "done"
    assert "contents of /a" in str([m.content for m in model.prompts[-1] if isinstance(m, ToolMessage)])
    attach = recorder.of("mcp.attach")[0]["data"]
    assert attach["ok"] is True and attach["tools"] == ["files_read"] and attach["server"] == "files"
    assert recorder.of("tool.call")[0]["data"]["source"] == "mcp:files"


def test_a_failed_server_is_reported_and_the_others_still_work(make_agent, recorder):
    model = ScriptedModel(script=[call("files_read", path="/a"), "ok"])
    broken = {"name": "broken", "command": sys.executable, "args": ["-c", "raise SystemExit(3)"]}
    run = make_agent(model=model, mcp=[broken, stdio_server(), "unset-name"], sinks=[recorder]).run("go")
    assert run.status == "done"
    reports = {e["data"]["server"]: e["data"] for e in recorder.of("mcp.attach")}
    assert reports["broken"]["ok"] is False and reports["broken"]["error"]
    assert reports["files"]["ok"] is True
    assert reports["unset-name"]["ok"] is False and "ADK_MCP_UNSET_NAME_URL" in reports["unset-name"]["error"]


def test_a_required_server_that_fails_ends_the_run_with_a_plain_message(make_agent):
    broken = {"name": "broken", "command": sys.executable, "args": ["-c", "raise SystemExit(3)"], "required": True}
    run = make_agent(["x"], mcp=[broken]).run("go")
    assert run.status == "failed" and "Required MCP server broken did not attach" in run.stop_reason


def test_mcp_tools_are_enforced(make_agent, recorder):
    model = ScriptedModel(script=[call("files_read", path="/a"), "ok"])
    agent = make_agent(model=model, mcp=[stdio_server(permission="file:read")], sinks=[recorder], permissions=[])
    agent.run("go")
    decision = [e for e in recorder.of("authz") if e["data"]["tool"] == "files_read"][0]["data"]
    assert decision["allow"] is False and decision["reason"] == "agent_lacks:file:read"


def test_mcp_tool_undeclared_with_a_map_is_denied(make_agent, recorder):
    model = ScriptedModel(script=[call("files_read", path="/a"), "ok"])
    make_agent(model=model, mcp=[stdio_server()], sinks=[recorder], permission_map=PermissionMap({})).run("go")
    decision = [e for e in recorder.of("authz") if e["data"]["tool"] == "files_read"][0]["data"]
    assert decision["reason"] == "undeclared_tool"


async def test_capabilities_report_mcp(make_agent):
    agent = make_agent(["x"], mcp=[stdio_server()])
    caps = await agent.capabilities()
    assert caps["mcp"][0]["ok"] and {"name": "files_read"}.items() <= next(t for t in caps["tools"] if t["name"] == "files_read").items()
    assert next(t for t in caps["tools"] if t["name"] == "files_read")["source"] == "mcp:files"
