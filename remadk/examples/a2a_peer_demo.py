"""A2A peer demo — a Master delegates to a *remote* agent over A2A.

Two Masters: a local orchestrator and a remote "math" peer exposed via an
``A2AServer``. The remote is wrapped as a ``RemoteAgent`` and registered as a
sub-agent, so the orchestrator delegates to it through the **same**
``delegate_to_<name>`` path it would use for an in-process worker — it never knows
the worker is remote. Runs offline (in-process transport + fake model)::

    uv run python examples/a2a_peer_demo.py
"""

import asyncio

from langchain_core.messages import AIMessage

from remadk import Master, run_master
from remadk.a2a import A2AServer, RemoteAgent
from remadk.models.factory import make_fake_chat_model


def _fake(*turns):
    return make_fake_chat_model(list(turns))


def _call(name, args, cid):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": cid}])


async def main() -> None:
    # --- the remote peer: its own Master, exposed as an A2A server -------------
    remote_master = Master(
        "math_peer",
        max_steps=4,
        model=_fake(_call("finish", {"summary": "42"}, "m")),
    )
    server = A2AServer(remote_master, url="http://math-peer.local/")
    print("Remote Agent Card:")
    card = server.agent_card()
    print(f"  name={card['name']}  url={card['url']}  protocol={card['protocolVersion']}")

    # --- consume it as a sub-agent of the local orchestrator -------------------
    remote = RemoteAgent.from_server("math_peer", server)
    orchestrator = Master(
        "orchestrator",
        sub_agents=[remote],
        max_steps=8,
        model=_fake(
            _call("delegate_to_math_peer", {"task": "what is 6 * 7?"}, "d"),
            _call("finish", {"summary": "The remote peer computed it."}, "f"),
        ),
    )

    async for ev in run_master(orchestrator, "Ask the math peer for 6*7", thread_id="a2a-demo"):
        if ev["type"] == "result":
            print("\nRESULT:", ev["text"])
            for name, info in ev["delegations"].items():
                print(f"  - {name} (remote): {info['result']}")


if __name__ == "__main__":
    asyncio.run(main())
