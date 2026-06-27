"""Eval harness demo — score a Master against declarative cases, offline.

Each case builds a fresh (fake-model) Master and asserts what the result must
contain / which sub-agents must be delegated to::

    uv run python examples/eval_suite.py
"""

import asyncio

from langchain_core.messages import AIMessage

from remadk import Agent, EvalCase, Master, run_eval
from remadk.models.factory import make_fake_chat_model


def _fake(*turns):
    return make_fake_chat_model(list(turns))


def _call(name, args, cid):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": cid}])


def build_master(case: EvalCase) -> Master:
    worker = Agent("worker", mode="single_shot", model=_fake(_call("finish", {"summary": "ok"}, "w")))
    return Master(
        "orchestrator",
        sub_agents=[worker],
        max_steps=8,
        model=_fake(
            _call("delegate_to_worker", {"task": case.input}, "d"),
            _call("finish", {"summary": f"handled: {case.input}"}, "f"),
        ),
    )


async def main() -> None:
    cases = [
        EvalCase("answers", "scaffold an API", expect_substrings=["handled: scaffold an API"]),
        EvalCase("delegates", "anything", expect_delegations=["worker"]),
        EvalCase("custom", "x", predicate=lambda res: res["text"].startswith("handled")),
    ]
    report = await run_eval(build_master, cases)
    print(report.render())
    raise SystemExit(0 if report.ok() else 1)


if __name__ == "__main__":
    asyncio.run(main())
