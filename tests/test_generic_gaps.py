"""Behaviour a product engine needed and ADK did not have: soft time budget, steering text, late inbox messages,
trim savings, host redaction, tool-flagged approvals with "always", class-specific tool hints, retry cap, live tool and
todo events, full-capture output, and the cap on parallel sub-agent tasks."""

import asyncio

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool

from adk import needs_approval, redaction
from adk.testing import ScriptedModel, call, calls


def tool_results(model):
    return [m for m in model.prompts[-1] if isinstance(m, ToolMessage)]


def human_texts(model):
    return [str(m.content) for m in model.prompts[-1] if isinstance(m, HumanMessage)]


# ---- limits ------------------------------------------------------------------------------------------------
def test_soft_time_budget_tells_the_agent_and_never_stops(make_agent, recorder):
    model = ScriptedModel(script=["finished"])
    run = make_agent(model=model, sinks=[recorder], limits={"retry_backoff_seconds": 0, "soft_seconds": 0.0001}).run("go")
    assert run.status == "done" and run.output == "finished"
    assert any("over the 0 s time budget" in t or "time budget" in t for t in human_texts(model))
    marks = [e["data"]["mark"] for e in recorder.of("limit.soft")]
    assert marks == [1.5]  # every mark crossed at once is told once, not four times


def test_retry_wait_is_capped(make_agent, recorder):
    attempts = []

    def flaky(messages):
        attempts.append(1)
        return RuntimeError("503 overloaded") if len(attempts) < 2 else "fine"

    run = make_agent(model=ScriptedModel(script=[flaky]), sinks=[recorder],
                     limits={"retry_backoff_seconds": 30, "retry_backoff_max_seconds": 0.01}).run("go")
    assert run.output == "fine"
    assert recorder.of("model.retry")[0]["data"]["delay_s"] == 0.01


# ---- inbox -------------------------------------------------------------------------------------------------
@tool
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


def test_steering_message_asks_for_an_acknowledgement_and_skips_blanks(make_agent, recorder):
    model = ScriptedModel(script=[call("add", a=1, b=1), "ok"])
    agent = make_agent(model=model, tools=[add], sinks=[recorder])

    async def main():
        run = await agent.runner.start("go", await agent.principal_for(None))
        await agent.runner.message(run.id, "   ")
        await agent.runner.message(run.id, "use metric units")
        return await agent.runner.wait(run.id)

    asyncio.run(main())
    steering = [t for t in human_texts(model) if "use metric units" in t]
    assert len(steering) == 1 and "Acknowledge it in one short line" in steering[0]
    assert recorder.of("inbox.read")[0]["data"]["count"] == 1


def test_a_message_sent_after_the_last_model_call_gets_its_own_turn(make_agent, recorder):
    holder = {}

    def answer_then_message_arrives(messages):
        holder["agent"].get(holder["run"]).inbox.append("one more thing: add a footer")
        return "first answer"

    model = ScriptedModel(script=[answer_then_message_arrives, "footer added"])
    agent = holder["agent"] = make_agent(model=model, sinks=[recorder])

    async def main():
        run = await agent.runner.start("go", await agent.principal_for(None))
        holder["run"] = run.id
        return await agent.runner.wait(run.id)

    run = asyncio.run(main())
    assert run.status == "done" and run.output == "footer added" and run.turns == 2 and run.inbox == []
    assert any("add a footer" in t and "Acknowledge" in t for t in human_texts(model))
    assert recorder.of("inbox.read")[-1]["data"]["after_turn"] is True


# ---- context and redaction ---------------------------------------------------------------------------------
@tool
def big(n: int) -> str:
    """A long output."""
    return f"line {n}\n" + "x" * 2000


def test_trim_reports_tokens_saved(make_agent, recorder):
    script = [call("big", f"c{i}", n=i) for i in range(9)] + ["done"]
    make_agent(model=ScriptedModel(script=script), tools=[big], sinks=[recorder],
               limits={"retry_backoff_seconds": 0, "trim_at_tokens": 1000}).run("go")
    trims = recorder.of("context.trim")
    assert trims and trims[0]["data"]["tokens_saved"] > 0 and trims[0]["data"]["stubbed"] >= 1


@pytest.fixture
def host_secrets():
    redaction.add_patterns([r"\bacme_[A-Za-z0-9]{12,}"])
    redaction.add_values(["a-db-held-secret-123", "short"])
    yield
    redaction.clear_extras()


@tool
def leaky() -> str:
    """Leaks host secrets."""
    return "token acme_ABCDEFGHIJKLMN and value a-db-held-secret-123 and short"


def test_host_patterns_and_values_are_redacted(make_agent, recorder, host_secrets):
    model = ScriptedModel(script=[call("leaky"), "ok"])
    make_agent(model=model, tools=[leaky], sinks=[recorder]).run("go")
    seen = tool_results(model)[0].content
    assert "acme_ABCDEFGHIJKLMN" not in seen and "a-db-held-secret-123" not in seen and seen.count("[REDACTED]") == 2
    assert "short" in seen  # under 8 characters: never masked
    assert "a-db-held-secret-123" not in str(recorder.events)


# ---- approvals ---------------------------------------------------------------------------------------------
@needs_approval
def deploy(target: str) -> str:
    """Deploy to a target."""
    return f"deployed {target}"


def test_a_tool_marked_needs_approval_waits_and_always_is_remembered_per_thread(make_agent, recorder):
    model = ScriptedModel(script=[call("deploy", "c1", target="a"), "done one"])
    agent = make_agent(model=model, tools=[deploy], sinks=[recorder])
    run = agent.run("ship", thread_id="t1")
    assert run.status == "waiting_approval" and run.approvals[0].permissions == ["needs_approval"]
    run = agent.approve(run.id, "c1", "always", by="alice")
    assert run.status == "done" and tool_results(model)[0].content == "deployed a"
    # the same thread: no question this time
    # the thread's transcript already holds two replies: the script continues from the third
    agent.model = ScriptedModel(script=["-", "-", call("deploy", "c2", target="b"), "done two"])
    second = agent.run("ship again", thread_id="t1")
    assert second.status == "done" and recorder.of("approval.remembered")[0]["data"]["tool"] == "deploy"
    # another thread asks again
    agent.model = ScriptedModel(script=[call("deploy", "c3", target="c"), "done three"])
    third = agent.run("ship elsewhere", thread_id="t2")
    assert third.status == "waiting_approval"


def test_capabilities_show_a_tool_that_needs_approval(make_agent):
    caps = asyncio.run(make_agent(tools=[deploy]).capabilities())
    assert next(t for t in caps["tools"] if t["name"] == "deploy")["needs_approval"] is True


# ---- self-heal hints ---------------------------------------------------------------------------------------
@tool
def missing() -> str:
    """Reads something that is not there."""
    raise FileNotFoundError("/data/x.csv")


@tool
def picky(n: int) -> str:
    """Rejects its input."""
    raise ValueError("n must be positive")


def test_tool_errors_get_a_hint_for_their_kind(make_agent):
    model = ScriptedModel(script=[calls(call("missing", "c1"), call("picky", "c2", n=-1)), "ok"])
    make_agent(model=model, tools=[missing, picky]).run("go")
    results = {m.tool_call_id: m.content for m in tool_results(model)}
    assert "does not exist" in results["c1"] and "/data/x.csv" in results["c1"]
    assert "Check the arguments" in results["c2"]


# ---- telemetry ---------------------------------------------------------------------------------------------
def test_tool_start_and_todo_events(make_agent, recorder):
    model = ScriptedModel(script=[call("write_todos", "c1", todos=[{"content": "write tests", "status": "pending"}]),
                                  call("add", "c2", a=1, b=2), "ok"])
    make_agent(model=model, tools=[add], sinks=[recorder]).run("go")
    starts = [e["data"]["tool"] for e in recorder.of("tool.start")]
    assert starts == ["write_todos", "add"]
    todo = recorder.of("todo")[0]["data"]
    assert todo["count"] == 1 and todo["items"][0]["text"] == "write tests"
    kinds = [e["type"] for e in recorder.events]
    assert kinds.index("tool.start") < kinds.index("tool.call")


def test_full_capture_keeps_the_tool_output(make_agent, recorder):
    model = ScriptedModel(script=[call("big", n=1), "ok"])
    make_agent(model=model, tools=[big], sinks=[recorder], telemetry={"capture": "full"},
               permissions=["telemetry:capture_full"]).run("go")
    data = recorder.of("tool.call")[0]["data"]
    assert len(data["output"]) > 2000 and len(data["output_preview"]) < 400


def test_metadata_capture_has_no_todo_text(make_agent, recorder):
    model = ScriptedModel(script=[call("write_todos", todos=[{"content": "secret plan", "status": "pending"}]), "ok"])
    make_agent(model=model, sinks=[recorder], telemetry={"capture": "metadata"}).run("go")
    assert "secret plan" not in str(recorder.events) and recorder.of("todo")[0]["data"]["count"] == 1


# ---- parallel cap ------------------------------------------------------------------------------------------
def test_at_most_n_sub_agent_tasks_run_from_one_reply(make_agent, recorder):
    main = ScriptedModel(script=[calls(*(call("task", f"t{i}", subagent_type="helper", description=f"part {i}")
                                         for i in range(4))), "main done"])
    sub = ScriptedModel(script=["sub done"])
    run = make_agent(model=main, models={"low": sub}, sinks=[recorder],
                     limits={"retry_backoff_seconds": 0, "max_parallel_tasks": 2},
                     subagents=[{"name": "helper", "description": "helps", "prompt": "help", "model": "low"}]).run("go")
    assert run.status == "done"
    results = {m.tool_call_id: str(m.content) for m in tool_results(main)}
    assert "sub done" in results["t0"] and "sub done" in results["t1"]
    assert "Not started: at most 2" in results["t2"] and "Not started" in results["t3"]
    assert len(recorder.of("task.capped")) == 2 and len(recorder.of("subagent.end")) == 2


def test_an_always_answer_survives_a_restart_while_another_approval_waits(make_agent):
    model = ScriptedModel(script=[calls(call("deploy", "c1", target="a"), call("deploy", "c2", target="b")), "done"])
    agent = make_agent(model=model, tools=[deploy])
    run = agent.run("ship both")
    assert sorted(a.id for a in run.approvals) == ["c1", "c2"]
    asyncio.run(agent.runner.approve(run.id, "c1", "always"))
    agent.store.records.clear()  # as after a restart: read back from disk
    assert agent.get(run.id).approvals[0].decision == "always"
    assert agent.approve(run.id, "c2").status == "done"
