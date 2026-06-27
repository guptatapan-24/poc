"""A2A interop — card, server task lifecycle, client, RemoteAgent delegation, ASGI.

All offline: in-process transport + a real Master driven by the fake chat model.
"""

import json

import pytest

from remadk import Master, run_master_result
from remadk.a2a import (
    A2AClient,
    A2AServer,
    RemoteAgent,
    TaskState,
    build_agent_card,
    make_asgi_app,
)
from remadk.a2a.card import WELL_KNOWN_PATH
from remadk.a2a.server import A2AError


def _remote_master(fm, tc, summary="remote-result"):
    return Master("remote_worker", max_steps=4, model=fm(tc("finish", {"summary": summary}, "f")))


# --- Agent Card ---------------------------------------------------------------
def test_agent_card_lists_subagents(fm, tc):
    from remadk import Agent

    sub = Agent("billing", model=fm(tc("finish", {"summary": "x"}, "f")), mode="single_shot")
    master = Master("orch", sub_agents=[sub], model=fm(tc("finish", {"summary": "x"}, "f")))
    card = build_agent_card(master, url="http://peer/", version="1.2.3").to_dict()
    assert card["name"] == "orch"
    assert card["version"] == "1.2.3"
    assert card["url"] == "http://peer/"
    assert any(s["id"] == "billing" for s in card["skills"])
    assert card["protocolVersion"]


# --- Task lifecycle -----------------------------------------------------------
@pytest.mark.asyncio
async def test_send_task_lifecycle_and_artifact(fm, tc):
    server = A2AServer(_remote_master(fm, tc))
    client = A2AClient.in_process(server)
    task = await client.send_task("do the thing")
    assert task["state"] == "completed"
    assert task["history"] == ["submitted", "working", "completed"]
    assert task["result"] == "remote-result"
    assert task["artifacts"][0]["parts"][0]["text"] == "remote-result"


@pytest.mark.asyncio
async def test_get_task_by_ref(fm, tc):
    server = A2AServer(_remote_master(fm, tc))
    client = A2AClient.in_process(server)
    sent = await client.send_task("x", inline=False)
    # by-ref delivery: only artifact metadata, no parts inlined
    assert "parts" not in sent["artifacts"][0]
    fetched = await client.get_task(sent["id"])
    assert fetched["artifacts"][0]["parts"][0]["text"] == "remote-result"


@pytest.mark.asyncio
async def test_cancel_terminal_is_noop(fm, tc):
    server = A2AServer(_remote_master(fm, tc))
    client = A2AClient.in_process(server)
    sent = await client.send_task("x")
    canceled = await client.cancel_task(sent["id"])
    assert canceled["state"] == "completed"  # already terminal -> unchanged


@pytest.mark.asyncio
async def test_unknown_method_errors(fm, tc):
    server = A2AServer(_remote_master(fm, tc))
    with pytest.raises(A2AError):
        await server.handle("does/notexist", {})


# --- RemoteAgent delegation (the headline: remote peer == sub-agent) ----------
@pytest.mark.asyncio
async def test_master_delegates_to_remote_agent(fm, tc):
    remote_server = A2AServer(_remote_master(fm, tc, summary="from-remote"))
    remote = RemoteAgent.from_server("remote_worker", remote_server)
    master = Master(
        "orch",
        sub_agents=[remote],
        max_steps=8,
        model=fm(
            tc("delegate_to_remote_worker", {"task": "subtask"}, "d"),
            tc("finish", {"summary": "orchestrated"}, "f"),
        ),
    )
    res = await run_master_result(master, "go", thread_id="s1")
    assert res["text"] == "orchestrated"
    # the remote peer's result folded back through the same delegation path
    assert res["delegations"]["remote_worker"]["result"] == "from-remote"


# --- Pure-ASGI HTTP surface (no port bind, no web framework) ------------------
async def _asgi_get(app, path):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    await app({"type": "http", "method": "GET", "path": path}, receive, send)
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, json.loads(body)


async def _asgi_post(app, payload):
    sent = []
    raw = json.dumps(payload).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(msg):
        sent.append(msg)

    await app({"type": "http", "method": "POST", "path": "/"}, receive, send)
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, json.loads(body)


@pytest.mark.asyncio
async def test_asgi_serves_card_at_well_known(fm, tc):
    app = make_asgi_app(A2AServer(_remote_master(fm, tc), url="http://h/"))
    status, card = await _asgi_get(app, WELL_KNOWN_PATH)
    assert status == 200
    assert card["name"] == "remote_worker"


@pytest.mark.asyncio
async def test_asgi_jsonrpc_send_and_error(fm, tc):
    app = make_asgi_app(A2AServer(_remote_master(fm, tc)))
    status, ok = await _asgi_post(
        app,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "message/send",
            "params": {"message": {"role": "user", "parts": [{"kind": "text", "text": "hi"}]}},
        },
    )
    assert status == 200
    assert ok["result"]["state"] == "completed"

    _, err = await _asgi_post(app, {"jsonrpc": "2.0", "id": 2, "method": "bad/method", "params": {}})
    assert err["error"]["code"] == -32601
