"""Minimal RemADK example — one Master, two sub-agents, scoped delegation.

Run offline with the bundled fake model (no API key needed)::

    uv run python examples/master_with_subagents.py

To use a real model instead, set ``REM_AI_*`` (e.g. REM_AI_API_KEY +
REM_AI_BASE_URL for OpenRouter) and replace the ``model=...`` args with a
``resolver`` — see ``Master.from_config`` / ``load_config``.
"""

import asyncio

from langchain_core.messages import AIMessage

from remadk import Agent, Master, run_master
from remadk.models.factory import make_fake_chat_model


def _fake(*turns):
    return make_fake_chat_model(list(turns))


def _call(name, args, cid):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": cid}])


async def main() -> None:
    researcher = Agent(
        "researcher",
        mode="single_shot",  # classifier/extractor shape: one turn, no loop
        model=_fake(_call("finish", {"summary": "facts: the sky scatters blue light"}, "r")),
    )
    writer = Agent(
        "writer",
        mode="single_shot",
        model=_fake(_call("finish", {"summary": "essay: 'Why the sky is blue' (120 words)"}, "w")),
    )
    master = Master(
        "orchestrator",
        sub_agents=[researcher, writer],
        max_steps=10,
        model=_fake(
            _call("delegate_to_researcher", {"task": "research why the sky is blue"}, "d1"),
            _call("delegate_to_writer", {"task": "write a short essay from the research"}, "d2"),
            _call("finish", {"summary": "Research gathered and essay written."}, "f"),
        ),
    )

    async for ev in run_master(master, "Explain why the sky is blue", thread_id="demo-1"):
        if ev["type"] == "event":
            e = ev["event"]
            print(f"  .. [{e['seq']}] {e['type']} {e['payload']}")
        elif ev["type"] == "result":
            print("\nRESULT:", ev["text"])
            for name, info in ev["delegations"].items():
                print(f"  - {name}: {info['result']}")


if __name__ == "__main__":
    asyncio.run(main())
