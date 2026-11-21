"""A thread and its "always" answers belong to one principal: nobody else inherits either."""

import pytest

from adk import Identity
from adk.context import RunRecord, principal_key
from adk.middleware import Approvals
from adk.runner import Conflict, ThreadForbidden
from adk.testing import ScriptedModel, call
from test_generic_gaps import deploy

ALICE, BOB = Identity(id="alice"), Identity(id="bob")


async def test_always_is_kept_per_principal_and_threads_are_owned(make_agent):
    model = ScriptedModel(script=[call("deploy", "c1", target="a"), "done"])
    agent = make_agent(model=model, tools=[deploy])
    run = await agent.arun("ship", user=ALICE, thread_id="T")
    run = await agent.aapprove(run.id, "c1", "always")
    assert run.status == "done"

    # B on T: still asked (the allowance is Alice's), checked where the middleware looks
    bob_run = RunRecord(agent=agent.spec.name, thread_id="T", principal=(await agent.principal_for(BOB)))
    ctx = agent.runner._context(bob_run)
    assert Approvals(ctx).remembered("deploy") is False
    alice_ctx = agent.runner._context(RunRecord(agent=agent.spec.name, thread_id="T",
                                                principal=await agent.principal_for(ALICE)))
    assert Approvals(alice_ctx).remembered("deploy") is True

    # B cannot start a run on Alice's thread
    with pytest.raises(ThreadForbidden):
        await agent.arun("mine now", user=BOB, thread_id="T")
    assert issubclass(ThreadForbidden, Conflict)

    # A again on T: no question
    agent.model = ScriptedModel(script=["-", "-", call("deploy", "c2", target="b"), "done again"])
    again = await agent.arun("ship again", user=ALICE, thread_id="T")
    assert again.status == "done" and any(e["type"] == "approval.remembered" for e in agent.events(again.id))


async def test_a_recorded_owner_wins_even_without_earlier_run_records(make_agent):
    agent = make_agent(["x"] * 3)
    agent.store.claim_thread("T2", "human:alice")
    with pytest.raises(ThreadForbidden):
        await agent.arun("go", user=BOB, thread_id="T2")
    assert (await agent.arun("go", user=ALICE, thread_id="T2")).status == "done"


def test_local_use_is_one_principal(make_agent):
    agent = make_agent(["one", "two"])
    first = agent.run("go", thread_id="T")
    assert agent.store.thread_owner("T") == "local"
    assert agent.run("again", thread_id="T").status == "done" and first.thread_id == "T"


def test_principal_keys():
    from adk import Principal
    agent_only = Principal(agent=Identity(id="bot"))
    assert principal_key(agent_only) == "agent:bot" and principal_key(agent_only, local=True) == "local"
    assert principal_key(Principal(agent=Identity(id="bot"), human=ALICE), local=True) == "human:alice"


def test_allowances_never_cross_principals(tmp_path):
    from adk.context import RunStore
    store = RunStore(tmp_path)
    store.allow("T", "human:alice", "deploy")
    assert store.allowed("T", "human:alice") == {"deploy"}
    assert store.allowed("T", "human:bob") == set() and store.allowed("U", "human:alice") == set()
