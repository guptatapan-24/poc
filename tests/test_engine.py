"""The real deepagents graph with a scripted model: compile, tools, sub-agents, middleware, limits."""

import asyncio

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool

from adk import Agent, ConfigError, Identity, PermissionMap, requires
from adk.middleware import cap_text
from adk.models import resolve_id
from adk.testing import ScriptedModel, call, calls


@tool
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@tool
def boom() -> str:
    """Always fails."""
    raise RuntimeError("the disk is on fire")


@tool
def leak() -> str:
    """Returns a secret."""
    return "the key is sk-ant-abcdefghijklmnopqrstuvwxyz"


def tool_results(model):
    return [m for m in model.prompts[-1] if isinstance(m, ToolMessage)]


def test_minimal_agent_runs(make_agent):
    run = make_agent(["hello there"]).run("hi")
    assert run.status == "done" and run.output == "hello there" and run.turns == 1 and run.steps == 1


async def test_async_api(make_agent):
    run = await make_agent(["hi"]).arun("hi")
    assert run.output == "hi"


def test_tool_call_goes_through_the_real_graph(make_agent):
    model = ScriptedModel(script=[call("add", a=2, b=3), "five"])
    run = make_agent(model=model, tools=[add]).run("sum")
    assert run.output == "five"
    assert tool_results(model)[0].content == "5"
    assert "add" in model.bound_tools[0] and "ls" in model.bound_tools[0] and "task" in model.bound_tools[0]


def test_plain_function_is_a_tool_and_keeps_requires(make_agent):
    @requires("math:add")
    def plus(a: int, b: int) -> int:
        """Add."""
        return a + b

    model = ScriptedModel(script=[call("plus", a=1, b=1), "x"])
    agent = make_agent(model=model, tools=[plus])
    agent.run("sum")
    assert "Permission denied" in tool_results(model)[0].content


def test_tool_exception_becomes_a_hint_not_a_crash(make_agent):
    model = ScriptedModel(script=[call("boom"), "recovered"])
    run = make_agent(model=model, tools=[boom]).run("go")
    assert run.status == "done" and run.output == "recovered"
    message = tool_results(model)[0]
    assert message.status == "error" and "the disk is on fire" in message.content


def test_transient_model_error_is_retried(make_agent, recorder):
    attempts = []

    def flaky(messages):
        attempts.append(1)
        return RuntimeError("503 overloaded") if len(attempts) < 3 else "fine"

    run = make_agent([flaky], sinks=[recorder]).run("go")
    assert run.output == "fine" and len(attempts) == 3
    assert len(recorder.of("model.retry")) == 2


def test_permanent_model_error_pauses_after_three_failures(make_agent, recorder):
    hook = []
    agent = make_agent([ValueError("bad request")], sinks=[recorder], on_pause=lambda run, why: hook.append(why))
    run = agent.run("go")
    assert run.status == "paused" and run.stop_reason == "repeated_failures" and run.failures == 3
    assert hook == ["repeated_failures"] and len(recorder.of("turn.failed")) == 3


def test_secrets_in_tool_output_never_reach_the_model_or_telemetry(make_agent, recorder):
    model = ScriptedModel(script=[call("leak"), "ok"])
    make_agent(model=model, tools=[leak], sinks=[recorder]).run("go")
    assert "sk-ant" not in tool_results(model)[0].content and "[REDACTED]" in tool_results(model)[0].content
    assert "sk-ant" not in str(recorder.events)


def test_big_tool_output_is_capped(make_agent):
    @tool
    def big() -> str:
        """Big."""
        return "x" * 5000

    model = ScriptedModel(script=[call("big"), "ok"])
    make_agent(model=model, tools=[big], limits={"tool_output_chars": 200}).run("go")
    content = tool_results(model)[0].content
    assert len(content) < 400 and "characters cut" in content
    assert cap_text("short", 10) == "short"


def test_old_tool_outputs_are_stubbed_in_state(make_agent, recorder):
    @tool
    def big(n: int) -> str:
        """Big."""
        return f"line {n}\n" + "x" * 2000

    script = [call("big", f"c{i}", n=i) for i in range(9)] + ["ok"]
    model = ScriptedModel(script=script)
    make_agent(model=model, tools=[big], sinks=[recorder], limits={"trim_at_tokens": 1000}).run("go")
    results = tool_results(model)
    assert len(results) == 9  # same messages, replaced in place by id
    assert results[0].content.startswith("[old output of big") and "line 0" in results[0].content
    assert results[-1].content.startswith("line 8")
    assert recorder.of("context.trim")


def test_step_limit_stops_the_run(make_agent, recorder):
    model = ScriptedModel(script=[call("add", f"c{i}", a=i, b=1) for i in range(10)])
    run = make_agent(model=model, tools=[add], sinks=[recorder], limits={"max_steps": 2}).run("go")
    assert run.status == "stopped" and run.stop_reason == "limit_steps"
    assert recorder.of("run.end")[0]["data"]["reason"] == "limit_steps"
    assert len(model.prompts) == 2


def test_warning_note_before_the_limit(make_agent, recorder):
    model = ScriptedModel(script=[call("add", f"c{i}", a=i, b=1) for i in range(8)] + ["ok"])
    make_agent(model=model, tools=[add], sinks=[recorder], limits={"max_steps": 10}).run("go")
    assert recorder.of("limit.warning") and any("Wrap up" in str(m.content) for m in model.prompts[-1])


def test_spend_limit_stops_the_run(make_agent):
    model = ScriptedModel(script=[call("add", f"c{i}", a=i, b=1) for i in range(10)],
                          usage={"input_tokens": 1000, "output_tokens": 0, "total_tokens": 1000})
    run = make_agent(model=model, tools=[add], limits={"max_spend_usd": 0.0025},
                     pricing={"scripted": {"input": 1.0, "output": 1.0}}).run("go")
    assert run.status == "stopped" and run.stop_reason == "limit_spend" and len(model.prompts) == 3


def test_unpriced_model_with_a_spend_limit_fails_closed(make_agent):
    model = ScriptedModel(script=[call("add", a=1, b=1), "ok"])
    run = make_agent(model=model, tools=[add], limits={"max_spend_usd": 5}).run("go")
    assert run.status == "stopped" and run.stop_reason == "limit_spend_unpriced"


def test_time_limit(make_agent):
    import time

    @tool
    def slow() -> str:
        """Slow."""
        time.sleep(0.15)
        return "ok"

    model = ScriptedModel(script=[call("slow", f"c{i}") for i in range(10)])
    run = make_agent(model=model, tools=[slow], limits={"max_seconds": 0.1}).run("go")
    assert run.status == "stopped" and run.stop_reason == "limit_time"


def test_end_date_stops_before_any_model_call(make_agent):
    model = ScriptedModel(script=["never"])
    run = make_agent(model=model, limits={"end_date": "2000-01-01T00:00:00"}).run("go")
    assert run.status == "stopped" and run.stop_reason == "end_date" and not model.prompts


def _subagent_script(inner):
    return ScriptedModel(script=[call("task", "t1", subagent_type="helper", description="do it"), "main done"]), ScriptedModel(script=inner)


def test_declared_subagent_runs_and_is_recorded(make_agent, recorder):
    main, sub = _subagent_script([call("add", a=1, b=2), "sub done"])
    agent = make_agent(model=main, models={"low": sub}, tools=[add], sinks=[recorder],
                       subagents=[{"name": "helper", "description": "helps", "prompt": "help", "model": "low"}])
    run = agent.run("go")
    assert run.output == "main done"
    assert "sub done" in str(tool_results(main)[0].content)
    assert recorder.of("subagent.start")[0]["data"]["subagent"] == "helper"
    assert recorder.of("subagent.end")[0]["data"]["status"] == "ok"
    tool_calls = {e["data"]["tool"]: e for e in recorder.of("tool.call")}
    assert tool_calls["task"]["data"]["source"] == "subagent" and tool_calls["add"]["data"]["source"] == "custom"
    assert run.steps == 4  # sub-agent steps count against the same limit
    assert {e["agent"] for e in recorder.of("model.call")} == {"tester", "helper"}


@pytest.mark.parametrize("subagent_type", ["helper", "general-purpose"])
def test_subagents_cannot_escape_enforcement(make_agent, recorder, subagent_type):
    """The general-purpose sub-agent deepagents adds by itself would not get custom middleware: ours replaces it."""
    @tool
    @requires("danger:do")
    def dangerous() -> str:
        """Dangerous."""
        raise AssertionError("must never run")

    def router(messages):
        inner = any(m.type == "human" and m.content == "do it" for m in messages)
        tried = any(isinstance(m, ToolMessage) for m in messages)
        if inner:
            return "gave up" if tried else call("dangerous")
        return "ok" if tried else call("task", "t1", subagent_type=subagent_type, description="do it")

    model = ScriptedModel(script=[router] * 5)
    agent = make_agent(model=model, tools=[dangerous], sinks=[recorder],
                       subagents=[{"name": "helper", "description": "h", "prompt": "p"}])
    agent.run("go")
    denied = [e for e in recorder.of("authz") if e["data"]["tool"] == "dangerous"]
    assert denied and denied[0]["data"]["allow"] is False


def test_every_tool_call_is_enforced_with_a_map_default_deny(make_agent, recorder):
    @tool
    def undeclared() -> str:
        """Not in the map."""
        raise AssertionError("must never run")

    model = ScriptedModel(script=[call("undeclared"), "ok"])
    agent = make_agent(model=model, tools=[undeclared], sinks=[recorder], permission_map=PermissionMap({"x.y": ["r"]}))
    agent.run("go")
    assert recorder.of("authz")[-1]["data"]["reason"] == "undeclared_tool"
    assert recorder.of("tool.call")[0]["data"]["status"] == "denied"


def test_builtin_write_needs_permission_with_a_map(make_agent):
    model = ScriptedModel(script=[call("write_file", file_path="/a.txt", content="x"), "ok"])
    agent = make_agent(model=model, permission_map=PermissionMap({}), permissions=["fs:read"])
    agent.run("go")
    assert "Permission denied" in tool_results(model)[0].content


def test_files_are_virtual_by_default(make_agent, tmp_path):
    model = ScriptedModel(script=[call("write_file", file_path="/note.txt", content="x"), "ok"])
    make_agent(model=model).run("go")
    assert not list(tmp_path.glob("note.txt"))


def test_skills_memory_and_knowledge_mounts_are_read_only(make_agent, tmp_path, recorder):
    (tmp_path / "skills" / "greet").mkdir(parents=True)
    (tmp_path / "skills" / "greet" / "SKILL.md").write_text("---\nname: greet\ndescription: Greets people.\n---\nSay hi.\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("reference text")
    (tmp_path / "mem").mkdir()
    (tmp_path / "mem" / "AGENTS.md").write_text("remember this fact")
    model = ScriptedModel(script=[call("read_file", "c1", file_path="/knowledge/0/a.md"),
                                  call("write_file", "c2", file_path="/knowledge/0/b.md", content="x"),
                                  call("read_file", "c3", file_path="/skills/0/greet/SKILL.md"), "ok"])
    make_agent(model=model, skills=["skills"], knowledge=["docs"], memory=["mem/AGENTS.md"], sinks=[recorder]).run("go")
    system = str(model.prompts[-1][0].content)
    assert "Skills System" in system and "greet" in system and "remember this fact" in system and "/knowledge/" in system
    results = tool_results(model)
    assert "reference text" in results[0].content and "denied" in results[1].content.lower()
    assert not (tmp_path / "docs" / "b.md").exists()
    sources = {e["data"]["call_id"]: e["data"]["source"] for e in recorder.of("tool.call")}
    assert sources["c1"] == "builtin" and sources["c3"] == "skill"
    context = recorder.of("model.call")[0]["data"]["context"]
    assert context["estimated"] and context["tokens"]["skills"] > 0 and context["tokens"]["memory"] > 0


def test_missing_skill_directory_says_so(make_agent):
    run = make_agent(skills=["nope"]).run("go")
    assert run.status == "failed" and "skills directory not found" in run.stop_reason


def test_inbox_message_reaches_the_next_step(make_agent):
    seen = []
    model = ScriptedModel(script=[call("add", a=1, b=1), lambda m: seen.append(str([x.content for x in m])) or "ok"])
    agent = make_agent(model=model, tools=[add])

    async def main():
        run = await agent.runner.start("go", await agent.principal_for(None))
        await agent.runner.message(run.id, "change of plan")
        return await agent.runner.wait(run.id)

    run = asyncio.run(main())
    assert "change of plan" in seen[0] and run.inbox == []


def test_model_resolution_by_env(monkeypatch):
    for k in ("ADK_MODEL", "ADK_MODEL_HIGH", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ConfigError, match="No model is configured"):
        resolve_id("mid")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert resolve_id("mid").startswith("openai:")
    monkeypatch.setenv("ADK_MODEL", "anthropic:one")
    assert resolve_id("mid") == "anthropic:one"
    monkeypatch.setenv("ADK_MODEL_HIGH", "openai:two")
    assert resolve_id("high") == "openai:two" and resolve_id("low") == "anthropic:one"
    assert resolve_id("plain") == "openai:plain"


def test_gateway_clients_are_built_from_env_without_calling_anything(monkeypatch):
    from adk.models import resolve_model

    monkeypatch.setenv("OPENAI_API_KEY", "k" * 10)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gateway.local/v1")
    model = resolve_model("openai:some-model")
    assert model.model_name == "some-model" and str(model.openai_api_base) == "http://gateway.local/v1" and model.max_retries == 0

    monkeypatch.setenv("ANTHROPIC_API_KEY", "k" * 10)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://gateway.local")
    model = resolve_model("anthropic:some-model")
    assert model.model == "some-model" and str(model.anthropic_api_url).startswith("http://gateway.local")


def test_model_error_message_is_plain(tmp_path, monkeypatch):
    for k in ("ADK_MODEL", "ADK_MODEL_MID", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    agent = Agent(name="a", prompt="p", state_dir=tmp_path)
    run = agent.run("hi")
    assert run.status == "failed" and "No model is configured" in run.stop_reason


def test_reserved_tool_names_are_refused(make_agent):
    @tool
    def goal_done() -> str:
        """A custom tool must not take over an internal name, which has no permission check."""
        return "x"

    with pytest.raises(ConfigError, match="pick others"):
        make_agent(tools=[goal_done])


def test_auth_on_needs_a_holder(make_agent, monkeypatch):
    import time

    import jwt

    monkeypatch.setenv("RUN_SECRET", "s" * 40)
    agent = make_agent(auth={"mode": "token", "secret_env": "RUN_SECRET"})
    token = jwt.encode({"agent": "tester", "sub": "a", "exp": time.time() + 60}, "s" * 40, algorithm="HS256")
    with pytest.raises(ConfigError, match="needs a holder"):
        agent.run("go", user=token)


def test_identity_user_only_with_auth_none(make_agent):
    model = ScriptedModel(script=[call("add", a=1, b=1), "ok"])
    run = make_agent(model=model, tools=[add]).run("x", user=Identity(id="alice"))
    assert run.principal.human.id == "alice"


def test_parallel_tool_calls(make_agent):
    model = ScriptedModel(script=[calls(call("add", "a", a=1, b=1), call("add", "b", a=2, b=2)), "ok"])
    make_agent(model=model, tools=[add]).run("x")
    assert sorted(m.content for m in tool_results(model)) == ["2", "4"]
