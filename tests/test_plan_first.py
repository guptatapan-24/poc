"""Plan first: one planning call, approval by the engine or a person (edit, revise, reject), then the work from a fresh
context holding only the request, the approved plan and the brief."""

import asyncio
import json

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from adk.runner import Conflict
from adk.testing import ScriptedModel

PLAN = {"needs_plan": True, "title": "Greeting page", "steps": ["Write the greeting", "Check the spelling"],
        "risks": []}


def planner(*answers):
    """A planning model: the first answer, or the second once a change was asked for."""
    def answer(messages):
        asked_change = any("The person's change" in str(m.content) for m in messages)
        return answers[1] if asked_change and len(answers) > 1 else answers[0]
    return ScriptedModel(script=[answer])


def humans(model, index=-1):
    return [str(m.content) for m in model.prompts[index] if isinstance(m, HumanMessage)]


def planned_agent(make_agent, plan_answer=json.dumps(PLAN), work=("built",), revised=None, **plan):
    work_model = ScriptedModel(script=list(work))
    plan_model = planner(plan_answer, *([revised] if revised else []))
    agent = make_agent(model=work_model, models={"low": plan_model},
                       plan={"enabled": True, "model": "low", **plan})
    return agent, work_model, plan_model


def test_auto_approved_plan_then_work_from_a_fresh_context(make_agent, recorder):
    agent, work, plan_model = planned_agent(make_agent)
    agent.extra_sinks.append(recorder)
    first = agent.run("hello", thread_id="chat", plan=False)  # an earlier turn on the same thread
    assert first.plan is None
    run = agent.run("Make a greeting page. It should be friendly.", thread_id="chat", brief="The site has one page.")
    assert run.status == "done" and run.output == "built"
    assert run.plan.status == "approved" and run.plan.by == "auto" and run.plan.steps == PLAN["steps"]
    first_message = humans(work)[0]
    assert "The approved plan" in first_message and "1. Write the greeting" in first_message
    assert "The site has one page." in first_message
    assert all("hello" != h for h in humans(work))  # the earlier transcript is not in the work's context
    assert run.graph_thread and run.graph_thread != run.thread_id
    planning_prompt = [str(m.content) for m in plan_model.prompts[0]]
    assert isinstance(plan_model.prompts[0][0], SystemMessage) and "The site has one page." in planning_prompt[1]
    purposes = [e["data"]["purpose"] for e in recorder.of("model.call") if e["run_id"] == run.id]
    assert purposes[0] == "plan" and purposes[1:] == ["agent"]
    assert run.steps == 2  # the planning call counts against the limits
    kinds = [e["type"] for e in recorder.events if e["run_id"] == run.id]
    assert kinds.index("plan.proposed") < kinds.index("plan.approved") < kinds.index("turn.start")


def test_plan_without_fresh_context_keeps_the_thread(make_agent):
    agent, work, _ = planned_agent(make_agent, work=("first", "second"), fresh_context=False)
    agent.run("hello", thread_id="chat", plan=False)
    run = agent.run("Make a page.", thread_id="chat")
    assert run.output == "second" and run.graph_thread is None and "hello" in humans(work)


def test_a_person_approves_an_edited_plan(make_agent, recorder):
    agent, work, _ = planned_agent(make_agent, approval="person")
    agent.extra_sinks.append(recorder)
    run = agent.run("Make a greeting page.")
    assert run.status == "waiting_approval" and run.approvals[0].id == "plan" and run.plan.status == "proposed"
    assert "Write the greeting" in run.approvals[0].args_preview
    assert work.prompts == []  # nothing ran yet
    with pytest.raises(Conflict, match="plan"):
        agent.resume(run.id)
    run = agent.approve(run.id, "plan", plan=["Write only the word hello", "  ", "Write only the word hello"], by="bob")
    assert run.status == "done" and run.plan.source == "edited" and run.plan.by == "bob"
    assert run.plan.steps == ["Write only the word hello"]
    first_message = humans(work)[0]
    assert "1. Write only the word hello" in first_message and "Check the spelling" not in first_message
    answered = recorder.of("approval.answered")[0]["data"]
    assert answered["tool"] == "plan" and answered["by"] == "bob"


def test_a_person_asks_for_a_revision_then_approves(make_agent):
    revised = json.dumps({**PLAN, "steps": ["Write the greeting", "Check the spelling", "Add a picture"]})
    agent, work, _ = planned_agent(make_agent, approval="person", revised=revised)
    run = agent.run("Make a greeting page.")
    with pytest.raises(Conflict, match="note"):
        agent.approve(run.id, "plan", "revise")
    run = agent.approve(run.id, "plan", "revise", note="add a picture")
    assert run.status == "waiting_approval" and run.plan.revisions == 1 and run.plan.steps[-1] == "Add a picture"
    run = agent.approve(run.id, "plan")
    assert run.status == "done" and "3. Add a picture" in humans(work)[0]


def test_a_rejected_plan_ends_the_run(make_agent):
    agent, work, _ = planned_agent(make_agent, approval="person")
    run = agent.approve(agent.run("Make a page.").id, "plan", "reject", note="not now")
    assert run.status == "cancelled" and run.stop_reason == "plan rejected: not now" and run.plan.status == "rejected"
    assert work.prompts == []


def test_a_plain_question_is_not_planned(make_agent, recorder):
    agent, work, _ = planned_agent(make_agent, plan_answer='{"needs_plan": false}', work=("It is blue.",))
    agent.extra_sinks.append(recorder)
    run = agent.run("What colour is the sky?")
    assert run.output == "It is blue." and run.plan is None and run.planning is False
    assert humans(work)[0] == "What colour is the sky?" and recorder.of("plan.skipped")


def test_an_unreadable_plan_falls_back_to_the_request(make_agent):
    agent, work, _ = planned_agent(make_agent, plan_answer="Sure! I will do it.", approval="person")
    run = agent.run("Make a page. Then make coffee.")
    assert run.plan.source == "fallback" and run.plan.steps == ["Make a page."]


def test_a_failing_plan_call_falls_back_too(make_agent, recorder):
    agent = make_agent(model=ScriptedModel(script=["built"]), models={"low": ScriptedModel(script=[ValueError("bad gateway reply")])},
                       plan={"enabled": True, "model": "low"}, sinks=[recorder])
    run = agent.run("Make a page.")
    assert run.output == "built" and run.plan.source == "fallback"
    assert "bad gateway reply" in recorder.of("plan.failed")[0]["data"]["error"]


def test_the_plan_model_defaults_to_the_agent_model_and_steps_are_capped(make_agent):
    many = json.dumps({"needs_plan": True, "steps": [f"step {i}" for i in range(20)]})
    run = make_agent(model=ScriptedModel(script=[many, "built"]), plan={"enabled": True, "max_steps": 3}).run("Do a lot.")
    assert run.plan.steps == ["step 0", "step 1", "step 2"]


def test_a_crash_after_approval_resumes_with_the_plan(make_agent):
    agent, work, _ = planned_agent(make_agent, approval="person")
    run = agent.run("Make a page.")
    run.plan.status = "approved"
    run.approvals, run.status = [], "paused"  # as if the process died before the work's first step was saved
    agent.store.save(run)
    resumed = agent.resume(run.id)
    assert resumed.status == "done" and "The approved plan" in humans(work)[0]


def test_plan_spec_rejects_typos(make_agent):
    from adk import ConfigError
    with pytest.raises(ConfigError, match="plan.aproval"):
        make_agent(plan={"enabled": True, "aproval": "person"})


def test_metadata_capture_keeps_the_plan_text_out_of_events(make_agent, recorder):
    agent = make_agent(model=ScriptedModel(script=["built"]), models={"low": planner(json.dumps(PLAN))},
                       plan={"enabled": True, "model": "low"}, telemetry={"capture": "metadata"}, sinks=[recorder])
    agent.run("Make a page.")
    assert "Write the greeting" not in str(recorder.events) and recorder.of("plan.proposed")[0]["data"]["steps"] == 2


def test_async_plan_approval(make_agent):
    agent, work, _ = planned_agent(make_agent, approval="person")

    async def main():
        run = await agent.arun("Make a page.")
        return await agent.aapprove(run.id, "plan")

    assert asyncio.run(main()).output == "built"
