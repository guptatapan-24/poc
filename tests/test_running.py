"""Continuous running: checkpoints, resume after a real kill, approvals, the progress watchdog, triggers, stops."""

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool

from adk import Agent, Decision, requires
from adk.testing import Hang, ScriptedModel, call, calls


@tool
def add(a: int, b: int) -> int:
    """Add."""
    return a + b


@tool
@requires("report:write")
def publish(text: str) -> str:
    """Publish."""
    return f"published {text}"


# ---- a real kill ---------------------------------------------------------------------------------------------
def test_killed_process_resumes_from_its_checkpoint(tmp_path):
    state, log = tmp_path / "state", tmp_path / "log.txt"
    script = Path(__file__).parent / "crash_agent.py"
    crashed = subprocess.run([sys.executable, str(script), str(state), str(log), "crash"], capture_output=True, timeout=120, text=True)
    assert crashed.returncode == 137, crashed.stderr[-2000:]
    lines = log.read_text().splitlines()
    assert lines[0] == "first" and lines[-1] == "second" and "unreachable" not in lines

    run_id = next(p.stem for p in (state / "runs").glob("*.json"))
    resumed = subprocess.run([sys.executable, str(script), str(state), str(log), "resume", run_id], capture_output=True, timeout=120, text=True)
    assert resumed.returncode == 0, resumed.stderr[-2000:]
    lines = log.read_text().splitlines()
    assert lines[-1] == "status:done:finished:1"
    # the first tool was checkpointed, so it did not run again; the interrupted one did
    assert lines.count("first") == 1 and lines.count("second") == 2
    # the same run, its events continue over the restart
    agent = Agent(name="crasher", prompt="x", state_dir=state)
    kinds = [e["type"] for e in agent.events(run_id)]
    assert "resume" in kinds and "checkpoint.continue" in kinds and kinds[-1] == "run.end"


def test_resume_does_not_repeat_a_turn_that_had_finished(make_agent):
    model = ScriptedModel(script=["one"])
    agent = make_agent(model=model)
    run = agent.run("go")
    # as if the process died after the graph finished but before the record said so
    run.status, run.turns = "running", 0
    agent.store.save(run)
    again = agent.resume(run.id)
    assert again.status == "done" and again.output == "one" and len(model.prompts) == 1


# ---- approvals ------------------------------------------------------------------------------------------------
def _approval_agent(make_agent, recorder=None, **kw):
    model = kw.pop("model", None) or ScriptedModel(script=[call("publish", "c1", text="x"), "after"])
    return make_agent(model=model, tools=[publish], permissions=["report:write"], approvals=["report:write"],
                      sinks=[recorder] if recorder else [], **kw), model


def test_approve_runs_the_tool(make_agent, recorder):
    agent, model = _approval_agent(make_agent, recorder)
    run = agent.run("go")
    assert run.status == "waiting_approval" and run.approvals[0].id == "c1" and run.approvals[0].tool == "publish"
    assert recorder.of("approval.requested")[0]["data"]["permissions"] == ["report:write"]
    run = agent.approve(run.id, "c1", by="alice")
    assert run.status == "done" and run.output == "after"
    results = [m for m in model.prompts[-1] if isinstance(m, ToolMessage)]
    assert results[0].content == "published x"
    answered = recorder.of("approval.answered")[0]["data"]
    assert answered["decision"] == "approve" and answered["by"] == "alice"


def test_reject_does_not_run_the_tool(make_agent):
    agent, model = _approval_agent(make_agent)
    run = agent.run("go")
    run = agent.approve(run.id, "c1", "reject", note="not today")
    assert run.status == "done"
    result = [m for m in model.prompts[-1] if isinstance(m, ToolMessage)][0]
    assert "A person said no" in result.content and "not today" in result.content


def test_approval_survives_a_restart(make_agent, tmp_path):
    agent, _ = _approval_agent(make_agent)
    run = agent.run("go")
    second, _ = _approval_agent(make_agent)  # a new process, same state dir
    assert second.get(run.id).status == "waiting_approval"
    assert second.approve(run.id, "c1").output == "after"


async def test_approval_pauses_only_that_thread(make_agent):
    agent, _ = _approval_agent(make_agent)
    principal = await agent.principal_for(None)
    waiting = await agent.runner.start("a", principal)
    await agent.runner.wait(waiting.id)
    assert waiting.status == "waiting_approval"
    other_model = ScriptedModel(script=["free"])
    agent.model = other_model
    other = await agent.runner.start("b", principal)
    await agent.runner.wait(other.id)
    assert other.status == "done" and other.output == "free" and waiting.status == "waiting_approval"
    assert waiting.thread_id != other.thread_id


def test_parallel_approvals_need_every_answer(make_agent):
    model = ScriptedModel(script=[calls(call("publish", "c1", text="a"), call("publish", "c2", text="b")), "after"])
    agent, _ = _approval_agent(make_agent, model=model)
    run = agent.run("go")
    assert {a.id for a in run.approvals} == {"c1", "c2"}
    run = agent.approve(run.id, "c1")
    assert run.status == "waiting_approval"
    run = agent.approve(run.id, "c2", "reject")
    assert run.status == "done"
    results = {m.tool_call_id: m.content for m in model.prompts[-1] if isinstance(m, ToolMessage)}
    assert results["c1"] == "published a" and "said no" in results["c2"]


def test_approval_inside_a_subagent(make_agent):
    def router(messages):
        inner = any(m.type == "human" and m.content == "do it" for m in messages)
        done = any(isinstance(m, ToolMessage) for m in messages)
        if inner:
            return "sub finished" if done else call("publish", "inner", text="x")
        return "all finished" if done else call("task", "t1", subagent_type="helper", description="do it")

    agent, _ = _approval_agent(make_agent, model=ScriptedModel(script=[router] * 5),
                               subagents=[{"name": "helper", "description": "h", "prompt": "p"}])
    run = agent.run("go")
    assert run.status == "waiting_approval" and run.approvals[0].id == "inner"
    run = agent.approve(run.id, "inner")
    assert run.status == "done" and run.output == "all finished"


def test_a_denied_call_never_asks_a_person(make_agent):
    model = ScriptedModel(script=[call("publish", "c1", text="x"), "after"])
    agent = make_agent(model=model, tools=[publish], permissions=[], approvals=["report:write"])
    assert agent.run("go").status == "done"


def test_permissions_are_checked_again_after_the_answer(make_agent):
    agent, _ = _approval_agent(make_agent, holder={"id": "h", "permissions": ["*"]})
    run = agent.run("go")
    agent.revoke("h")
    run = agent.approve(run.id, "c1")
    assert run.status == "paused" and run.stop_reason == "holder_removed"


# ---- the watchdog ---------------------------------------------------------------------------------------------
def test_hung_model_restarts_from_checkpoint(make_agent, recorder):
    attempts = []

    def hang_once(messages):
        attempts.append(1)
        return Hang() if len(attempts) == 1 else "recovered"

    model = ScriptedModel(script=[call("add", a=1, b=1), hang_once])
    agent = make_agent(model=model, tools=[add], sinks=[recorder], limits={"stall_seconds": 0.3, "retry_backoff_seconds": 0})
    run = agent.run("go")
    assert run.status == "done" and run.output == "recovered" and len(attempts) == 2
    assert recorder.of("stall")[0]["data"]["kind"] == "stalled" and recorder.of("resume")
    assert recorder.of("checkpoint.continue")
    assert [m.content for m in model.prompts[-1] if isinstance(m, ToolMessage)] == ["2"]  # the tool did not run twice


def test_three_stalls_pause_and_call_the_hook(make_agent, recorder):
    hook = []
    agent = make_agent([Hang()], sinks=[recorder], on_pause=lambda run, why: hook.append((run.id, why)),
                       limits={"stall_seconds": 0.2, "retry_backoff_seconds": 0})
    run = agent.run("go")
    assert run.status == "paused" and run.stop_reason == "no_progress" and run.failures == 3
    assert hook == [(run.id, "no_progress")] and len(recorder.of("stall")) == 3


@pytest.mark.timeout(180)  # thousands of model calls by design: ~65 s alone on 0.2.0, close to the 90 s default
def test_an_alive_agent_repeating_itself_is_not_progress(make_agent, recorder):
    """Liveness alone would never catch this: model and tool keep answering, always the same."""
    @tool
    def poll() -> str:
        """Poll."""
        time.sleep(0.02)
        return "still nothing"

    model = ScriptedModel(script=[call("poll", "same")] * 100000)
    agent = make_agent(model=model, tools=[poll], sinks=[recorder],
                       limits={"stall_seconds": 0.5, "retry_backoff_seconds": 0, "max_steps": 100000})
    run = agent.run("go")
    assert run.status == "paused" and run.stop_reason == "no_progress"
    assert len(model.prompts) > 5  # it really was alive the whole time


def test_new_results_keep_a_slow_agent_alive(make_agent):
    @tool
    def work(n: int) -> str:
        """Work."""
        time.sleep(0.1)
        return f"step {n}"

    model = ScriptedModel(script=[call("work", f"c{i}", n=i) for i in range(6)] + ["done"])
    run = make_agent(model=model, tools=[work], limits={"stall_seconds": 0.35}).run("go")
    assert run.status == "done" and run.failures == 0


def test_paused_run_resumes_when_someone_acts(make_agent):
    state = {"hang": True}
    model = ScriptedModel(script=[lambda m: Hang() if state["hang"] else "better now"])
    agent = make_agent(model=model, limits={"stall_seconds": 1, "max_failures": 1, "retry_backoff_seconds": 0})
    run = agent.run("go")
    assert run.status == "paused"
    state["hang"] = False
    run = agent.resume(run.id)
    assert run.status == "done" and run.output == "better now"


# ---- continuous turns ------------------------------------------------------------------------------------------
def test_continuous_turns_on_one_thread_until_goal_done(make_agent, recorder):
    model = ScriptedModel(script=[call("add", "a", a=1, b=1), "turn one over", call("add", "b", a=2, b=2), call("goal_done", summary="all done"), "bye"])
    agent = make_agent(model=model, tools=[add], sinks=[recorder])
    run = agent.run("reach the goal", continuous=True)
    assert run.status == "done" and run.stop_reason == "goal_done" and run.goal_summary == "all done" and run.turns == 2
    assert "goal_done" in model.bound_tools[0]
    humans = [m.content for m in model.prompts[-1] if m.type == "human"]
    assert humans == ["reach the goal", "Continue working towards the goal."]  # one thread, history kept
    assert len(recorder.of("turn.start")) == 2 and len(recorder.of("turn.end")) == 2


def test_goal_done_is_not_offered_to_a_single_turn(make_agent):
    model = ScriptedModel(script=["x"])
    make_agent(model=model).run("go")
    assert "goal_done" not in model.bound_tools[0]


def test_continuous_stops_on_limit(make_agent):
    model = ScriptedModel(script=[f"turn {i}" for i in range(50)])
    run = make_agent(model=model, limits={"max_steps": 3}).run("go", continuous=True)
    assert run.status == "stopped" and run.stop_reason == "limit_steps" and run.turns == 3


def test_turns_that_say_nothing_new_pause_the_run(make_agent):
    model = ScriptedModel(script=["same"] * 50)
    run = make_agent(model=model, limits={"retry_backoff_seconds": 0}).run("go", continuous=True)
    assert run.status == "paused" and run.stop_reason == "no_progress"


async def test_every_trigger_paces_turns_and_idle_time_is_free(make_agent):
    model = ScriptedModel(script=["all quiet"] * 50)
    agent = make_agent(model=model, trigger={"every": 0.2, "input": "check"}, limits={"max_steps": 3})
    run = await agent.runner.start("check", await agent.principal_for(None), continuous=True, trigger="schedule")
    started = time.time()
    await agent.runner.wait(run.id)
    assert run.status == "stopped" and run.stop_reason == "limit_steps" and run.turns == 3
    assert time.time() - started >= 0.4  # two waits
    assert run.active_seconds < time.time() - started  # waiting is not work
    humans = [m.content for m in model.prompts[-1] if m.type == "human" and m.name != "limits"]
    assert humans == ["check"] * 3
    assert run.failures == 0  # the same answer on a schedule is healthy, not a stall


async def test_limits_can_reset_every_turn(make_agent):
    model = ScriptedModel(script=[f"t{i}" for i in range(6)] + [call("add", f"c{i}", a=i, b=1) for i in range(5)])
    agent = make_agent(model=model, tools=[add], trigger={"every": 0.05, "input": "check"},
                       limits={"max_steps": 2, "per": "turn", "end_date": None})
    run = await agent.runner.start("check", await agent.principal_for(None), continuous=True, trigger="schedule")
    await asyncio.sleep(0.5)
    await agent.runner.cancel(run.id)
    assert run.turns > 2  # more turns than the per-run budget would have allowed


async def test_end_date_ends_an_idle_run(make_agent):
    import datetime as dt

    soon = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=3)).isoformat()  # room for the first turn on a busy machine
    agent = make_agent(model=ScriptedModel(script=["x"] * 5), trigger={"every": "1h", "input": "check"}, limits={"end_date": soon})
    run = await agent.runner.start("check", await agent.principal_for(None), continuous=True, trigger="schedule")
    await agent.runner.wait(run.id)
    assert run.status == "stopped" and run.stop_reason == "end_date" and run.turns == 1


async def test_cron_trigger_waits_for_its_minute(make_agent):
    model = ScriptedModel(script=["x"])
    agent = make_agent(model=model, trigger={"cron": "0 0 1 1 *", "input": "check"})
    run = await agent.runner.start("check", await agent.principal_for(None), continuous=True, trigger="schedule", wait_first=True)
    await asyncio.sleep(0.3)
    assert run.status == "idle" and run.next_turn_at > time.time() and not model.prompts
    await agent.runner.cancel(run.id)
    assert run.status == "cancelled"


# ---- stops ------------------------------------------------------------------------------------------------------
async def test_cancel_stops_a_hung_call_quickly(make_agent):
    agent = make_agent([Hang()])
    run = await agent.runner.start("go", await agent.principal_for(None))
    await asyncio.sleep(0.3)
    started = time.time()
    await agent.runner.cancel(run.id)
    assert run.status == "cancelled" and time.time() - started < 3


async def test_kill_switch_stops_everything_and_survives_restart(make_agent):
    agent = make_agent([Hang()])
    principal = await agent.principal_for(None)
    runs = [await agent.runner.start("go", principal) for _ in range(2)]
    await asyncio.sleep(0.2)
    await agent.runner.kill("incident")
    assert {r.status for r in runs} == {"stopped"} and runs[0].stop_reason == "incident"
    from adk.runner import Conflict
    with pytest.raises(Conflict, match="killed"):
        await agent.runner.start("again", principal)
    restarted = make_agent(["x"])
    with pytest.raises(Conflict, match="killed"):
        await restarted.runner.start("again", principal)
    restarted.revive()
    run = await restarted.runner.start("again", principal)
    await restarted.runner.wait(run.id)
    assert run.status == "done"


def test_a_finished_run_cannot_be_resumed(make_agent):
    from adk.runner import Conflict

    agent = make_agent(["x"])
    run = agent.run("go")
    with pytest.raises(Conflict, match="cannot be resumed"):
        agent.resume(run.id)


async def test_thread_cannot_be_taken_over_or_shared(make_agent):
    from adk import Identity
    from adk.runner import Conflict

    agent = make_agent(["x"] * 5)
    first = await agent.arun("go", user=Identity(id="alice"))
    with pytest.raises(Conflict, match="someone else"):
        await agent.arun("mine now", user=Identity(id="mallory"), thread_id=first.thread_id)
    second = await agent.arun("more", user=Identity(id="alice"), thread_id=first.thread_id)
    assert second.status == "done"


# ---- principals changing under a running agent -----------------------------------------------------------------
def test_holder_removed_mid_run_pauses_and_calls_the_hook(make_agent, recorder):
    hook = []

    @tool
    def fire_the_holder() -> str:
        """The holder leaves while the agent works."""
        agent.revoke("h")
        return "ok"

    model = ScriptedModel(script=[call("fire_the_holder"), "must not be reached"])
    agent = make_agent(model=model, tools=[fire_the_holder], holder={"id": "h"}, sinks=[recorder],
                       on_pause=lambda run, why: hook.append(why))
    run = agent.run("go")
    assert run.status == "paused" and run.stop_reason == "holder_removed" and hook == ["holder_removed"]
    assert len(model.prompts) == 1
    assert recorder.of("authz")[-1]["data"]["reason"] == "holder_removed"
    # still paused after a resume, until the holder is back
    assert agent.resume(run.id).status == "paused"
    agent.restore("h")
    assert agent.resume(run.id).status == "done"


def test_revocation_survives_restart(make_agent):
    agent = make_agent(["x"], holder={"id": "h"})
    agent.revoke("h")
    again = make_agent(["x"], holder={"id": "h"})
    assert again.run("go").status == "paused"


def test_decider_pause_at_turn_start(make_agent):
    class Gone:
        async def decide(self, principal, permission, tool):
            return Decision(allow=False, reason="holder_removed", subject="holder", pause=True)

    model = ScriptedModel(script=["x"])
    run = make_agent(model=model, decider=Gone()).run("go")
    assert run.status == "paused" and not model.prompts


def test_decider_denial_at_turn_start_ends_the_run(make_agent):
    class No:
        async def decide(self, principal, permission, tool):
            return Decision(allow=False, reason="not today", subject="policy")

    run = make_agent(["x"], decider=No()).run("go")
    assert run.status == "cancelled" and "not today" in run.stop_reason


def test_expired_human_token_pauses_and_a_fresh_one_resumes(make_agent, monkeypatch):
    import jwt

    secret = "s" * 40
    monkeypatch.setenv("RUN_SECRET", secret)

    def token(ttl, sub="alice"):
        return jwt.encode({"agent": "tester", "sub": sub, "exp": time.time() + ttl, "permissions": ["x:y"]}, secret, algorithm="HS256")

    @tool
    def wait_for_expiry() -> str:
        """Time passes."""
        agent.authorizer.now = lambda: time.time() + 1000
        return "ok"

    model = ScriptedModel(script=[call("wait_for_expiry"), "finished"])
    agent = make_agent(model=model, tools=[wait_for_expiry], auth={"mode": "token", "secret_env": "RUN_SECRET"}, holder={"id": "h"})
    run = agent.run("go", user=token(60))
    assert run.status == "paused" and run.stop_reason == "human_token_expired"
    from adk.runner import Conflict
    with pytest.raises(Conflict, match="same person"):
        agent.resume(run.id, user=token(60, sub="mallory"))
    agent.authorizer.now = time.time
    run = agent.resume(run.id, user=token(600))
    assert run.status == "done" and run.output == "finished"


async def test_acancel_stops_a_run_from_async_code(make_agent):
    agent = make_agent(model=ScriptedModel(script=["x"] * 5), trigger={"every": "1h", "input": "check"})
    run = await agent.runner.start("check", await agent.principal_for(None), continuous=True, trigger="schedule")
    record = await agent.acancel(run.id, "owner stopped it")
    assert record.status == "cancelled" and record.id == run.id
