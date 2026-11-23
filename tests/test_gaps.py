"""The engine gaps a product found building on 0.2.0, closed generically: lean surfaces, per-agent endpoints, per-run
narrowing, sinks and middleware, refusals that reach products, streamed model text."""

import uuid

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool

from adk import ConfigError, PermissionMap
from adk.middleware import path_writable
from adk.models import resolve_model
from adk.spec import Endpoint
from adk.telemetry import ModelCallRecorder
from adk.testing import ScriptedModel, call


@tool
def note(text: str) -> str:
    """Keep a note."""
    return "kept"


@tool
def keep(path: str, text: str) -> str:
    """Write a file of the product's own."""
    return f"wrote {path}"


# ---- gap 2 + 10: [surface] -------------------------------------------------------------------------------
def test_builtins_can_be_taken_away(make_agent, recorder):
    model = ScriptedModel(script=[call("write_file", file_path="/x.txt", content="x"), "ok"])
    agent = make_agent(model=model, tools=[note], sinks=[recorder], surface={"offered": ["note", "read_file"]})
    run = agent.run("go")
    assert model.bound_tools[0] == ["note", "read_file"]  # nothing else offered, in this order
    denied = recorder.of("tool.denied")
    assert denied and denied[0]["data"]["tool"] == "write_file" and denied[0]["data"]["reason"] == "not_offered"
    assert run.status == "done"


def test_builtin_prompt_off_sends_only_the_agent_prompt(make_agent):
    model = ScriptedModel(script=["ok"])
    make_agent(model=model, prompt="Only this.", surface={"builtin_prompt": False}).run("go")
    system = model.prompts[0][0]
    assert isinstance(system, SystemMessage) and system.content == "Only this."


def test_writable_paths(make_agent):
    model = ScriptedModel(script=[call("keep", "c1", path="/src/a.py", text="x"), call("keep", "c2", path="/tests/t.py", text="y"),
                                  call("keep", "c3", path="/tests/../src/a.py", text="z"), call("execute", command="rm -rf /"),
                                  "ok"])
    agent = make_agent(model=model, tools=[keep], surface={"writable": ["/tests/**"], "write_tools": ["keep"]})
    run = agent.run("go")
    steps = agent.trace(run.id).steps
    statuses = [(s.data.get("tool"), s.status) for s in steps if s.kind in ("tool", "edit")]
    assert statuses == [("keep", "denied"), ("keep", "ok"), ("keep", "denied"), ("execute", "denied")]
    assert path_writable("tests/t.py", ["/tests/**"]) and not path_writable("/tests/../x", ["/tests/**"])
    assert path_writable("/a/b/test_x.py", ["**/test_*.py"])


def test_short_descriptions(make_agent):
    model = ScriptedModel(script=["ok"])
    make_agent(model=model, tools=[note], surface={"descriptions": {"note": "Note it."}}).run("go")
    assert model.bound_tools[0] == ["note"] or "note" in model.bound_tools[0]  # still offered


# ---- gap 4: per-agent endpoint ---------------------------------------------------------------------------
def test_endpoint_reads_its_own_env(monkeypatch):
    monkeypatch.setenv("TEAM_GATEWAY_URL", "http://gateway.invalid/v1")
    monkeypatch.setenv("TEAM_GATEWAY_KEY", "k" * 24)
    ep = Endpoint(api_key_env="TEAM_GATEWAY_KEY", base_url_env="TEAM_GATEWAY_URL", tiers={"mid": "some-model"})
    model = resolve_model("mid", None, ep)
    assert model.model_name == "some-model" and str(model.openai_api_base) == "http://gateway.invalid/v1"
    assert model.openai_api_key.get_secret_value() == "k" * 24
    with pytest.raises(ConfigError, match="endpoint.tiers"):
        resolve_model("high", None, ep)
    monkeypatch.delenv("TEAM_GATEWAY_KEY")
    with pytest.raises(ConfigError, match="TEAM_GATEWAY_KEY") as err:
        resolve_model("mid", None, ep)
    assert "k" * 24 not in str(err.value)
    assert resolve_model("mid", {"mid": "obj"}, ep) == "obj"  # an injected model still wins


def test_endpoint_in_a_spec(make_agent, monkeypatch):
    monkeypatch.delenv("TEAM_KEY", raising=False)
    agent = make_agent(model=None, endpoint={"api_key_env": "TEAM_KEY", "tiers": {"mid": "m"}}, name="ep")
    agent.model = None
    run = agent.run("go")
    assert run.status == "failed" and "TEAM_KEY" in run.stop_reason


# ---- gap 5: per-run narrowing ----------------------------------------------------------------------------
def test_run_deny_narrows_one_run_only(make_agent):
    model = ScriptedModel(script=[call("note", text="a"), "ok"])
    agent = make_agent(model=model, tools=[note])
    run = agent.run("go", deny=["note"])
    denied = [s for s in agent.trace(run.id).steps if s.status == "denied"]
    assert denied and denied[0].data["reason"] == "run_denied:note"
    model2 = ScriptedModel(script=[call("note", text="a"), "ok"])
    agent.model = model2
    run2 = agent.run("go", thread_id=uuid.uuid4().hex)
    assert not [s for s in agent.trace(run2.id).steps if s.status == "denied"]


def test_run_deny_by_permission(make_agent):
    pmap = PermissionMap({}, tools={"note": "notes:write"})
    agent = make_agent([call("note", text="a"), "ok"], tools=[note], permissions=["notes:write"], permission_map=pmap)
    run = agent.run("go", deny=["notes:*"])
    assert any(s.data.get("reason") == "run_denied:notes:*" for s in agent.trace(run.id).steps)


# ---- gap 12: per-run sinks and middleware ----------------------------------------------------------------
class Seen(AgentMiddleware):
    def __init__(self, log):
        super().__init__()
        self.log = log

    @property
    def name(self):
        return f"Seen-{id(self)}"

    async def awrap_model_call(self, request, handler):
        self.log.append("model")
        return await handler(request)

    def on_tool_denied(self, ctx, tool, args, reason):
        self.log.append(f"denied:{tool}:{reason}")


def test_per_run_sinks_and_middleware(make_agent, recorder):
    other = type(recorder)()
    agent = make_agent(["one", "two"])
    log = []
    first = agent.run("a", sinks=[recorder], middleware=[Seen(log)])
    second = agent.run("b", sinks=[other], thread_id=uuid.uuid4().hex)
    assert {e["run_id"] for e in recorder.events} == {first.id}
    assert {e["run_id"] for e in other.events} == {second.id}
    assert log == ["model"]  # only the run it was given to


# ---- gap 13: refusals reach extension middleware ---------------------------------------------------------
def test_refusals_reach_extension_middleware(make_agent, recorder):
    log = []
    pmap = PermissionMap({}, tools={"note": "notes:write"})
    agent = make_agent([call("note", text="a"), "ok"], tools=[note], permission_map=pmap, middleware=[Seen(log)],
                       sinks=[recorder])
    agent.run("go")
    assert "denied:note:agent_lacks:notes:write" in log
    assert recorder.of("tool.denied")[0]["data"]["reason"] == "agent_lacks:notes:write"


# ---- gap 6: streamed model text --------------------------------------------------------------------------
class _Ctx:
    def __init__(self, recorder, capture="preview", model_text=True):
        from adk.spec import AgentSpec
        from adk.telemetry import Telemetry

        self.spec = AgentSpec.build({"name": "s", "prompt": "p", "telemetry": {"model_text": model_text}})
        self.telemetry = Telemetry("r", "s", [recorder])
        self.capture, self.trace = capture, None

    def price(self, *a):
        return None

    def add_usage(self, *a):
        pass


def test_streamed_text_is_sent_in_pieces(recorder):
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, LLMResult

    rec = ModelCallRecorder(_Ctx(recorder))
    rid = uuid.uuid4()
    rec.on_chat_model_start({}, [[HumanMessage(content="hi")]], run_id=rid)
    for piece in ["Hello ", "there.\n", "x" * 90]:
        rec.on_llm_new_token(piece, run_id=rid)
    rec.on_llm_end(LLMResult(generations=[[ChatGeneration(message=AIMessage(content="Hello there.\n" + "x" * 90))]]),
                   run_id=rid)
    texts = recorder.of("model.text")
    assert [e["data"]["delta"] for e in texts] == [True, True, False]
    assert texts[0]["data"]["text"] == "Hello there.\n" and texts[-1]["data"]["text"].endswith("x" * 90)


def test_no_streamed_text_without_consent(recorder):
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, LLMResult

    rec = ModelCallRecorder(_Ctx(recorder, model_text=False))
    rid = uuid.uuid4()
    rec.on_chat_model_start({}, [[HumanMessage(content="hi")]], run_id=rid)
    rec.on_llm_new_token("secret words\n", run_id=rid)
    rec.on_llm_end(LLMResult(generations=[[ChatGeneration(message=AIMessage(content="secret words"))]]), run_id=rid)
    assert [e["data"].get("text") for e in recorder.of("model.text")] == [None]
