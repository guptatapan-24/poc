"""Run entrypoints — ``run_master`` (streaming) + ``run_batch`` (parallel).

Single-root invariant: only a :class:`~remadk.agent.master.Master` may be a root.
Passing a bare :class:`~remadk.agent.base.Agent` raises ``TypeError`` here.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional

from .activity.records import ActivityLog
from .agent.base import Agent
from .agent.loop import RUN_ID_KEY
from .agent.master import Master
from .agent.result import result_text
from .streaming.events import EventStream
from .tools.base import ToolContext


def _require_master(master: Any) -> Master:
    if not isinstance(master, Master) or not getattr(master, "is_root", False):
        raise TypeError(
            "run_master requires a Master (single-root invariant). "
            "An Agent is a sub-agent and cannot be a root."
        )
    return master


async def run_master(
    master: Master,
    user_input: str | List[Any],
    *,
    thread_id: str = "",
    run_id: str = "",
    checkpointer: Any = None,
    global_summary: str = "",
    ctx: Optional[ToolContext] = None,
    stream: Optional[EventStream] = None,
    activity: Optional[ActivityLog] = None,
) -> AsyncIterator[Dict[str, Any]]:
    """Run a Master, streaming granular seq events; ends with a result event.

    Yields the live event tail (llm_turn / tool_result / delegation / status),
    each carrying a monotonic ``seq`` so a reconnecting client can resume via
    ``stream.replay(since_seq)``. Records the run in ``activity`` (audit +
    continuity). Pass your own ``stream``/``activity`` to share across runs.
    """
    master = _require_master(master)
    run_id = run_id or uuid.uuid4().hex[:12]
    thread_id = thread_id or f"sess-{run_id}"
    ctx = ctx or ToolContext()
    master.seed_runtime(ctx, thread_id=thread_id, global_summary=global_summary)

    # Wire the event stream into ctx.emit (a callable ref -> survives node copies).
    stream = stream if stream is not None else EventStream()
    stream.bind(run_id=run_id, thread_id=thread_id)
    ctx.emit = stream.emit
    activity = activity if activity is not None else ActivityLog()
    goal = master._goal_of(user_input)
    activity.start(run_id=run_id, agent=master.name, thread_id=thread_id, goal=goal)

    cp = checkpointer if checkpointer is not None else master.checkpointer
    if cp is not None:
        ctx.extras["checkpointer"] = cp  # shared down to delegated child threads
    graph = master.build_graph(checkpointer=cp, default_resolver=master._resolver)
    config = {
        "configurable": {"thread_id": thread_id, RUN_ID_KEY: run_id, "remadk_ctx": ctx},
        "recursion_limit": max(4, master.loop.max_steps * 2 + 2),
    }

    final_state: Dict[str, Any] = {}
    last_seq = 0
    status = "completed"
    try:
        with master._tracer.span(
            f"run:{master.name}", kind="run", run_id=run_id, thread_id=thread_id
        ):
            # ``values`` mode yields the full accumulated state after each step.
            async for state in graph.astream(
                master._seed_state(user_input), config=config, stream_mode="values"
            ):
                final_state = state
                # Drain any events emitted during this super-step, in seq order.
                for ev in stream.replay(last_seq):
                    last_seq = ev.seq
                    yield {"type": "event", "event": ev.to_dict()}
            master._post_learn(final_state, goal)
    except Exception:
        status = "failed"
        activity.finish(run_id, status="failed", steps=final_state.get("steps", 0))
        raise
    activity.finish(
        run_id, status=status, steps=final_state.get("steps", 0), outcome=result_text(final_state)
    )
    yield {
        "type": "result",
        "run_id": run_id,
        "thread_id": thread_id,
        "text": result_text(final_state),
        "delegations": final_state.get("delegations", {}),
        "last_seq": last_seq,
        "state": final_state,
    }


async def run_master_result(master: Master, user_input: str, **kw: Any) -> Dict[str, Any]:
    """Convenience: drain ``run_master`` and return the final result event."""
    result: Dict[str, Any] = {}
    async for ev in run_master(master, user_input, **kw):
        if ev["type"] == "result":
            result = ev
    return result


async def run_batch(
    master: Master,
    inputs: List[str],
    *,
    max_concurrency: int = 4,
    checkpointer: Any = None,
) -> List[Dict[str, Any]]:
    """Run many tasks concurrently (each its own thread) with bounded fan-out.

    The reusable half of bulk execution — reliable parallel *running* with
    checkpointing, no RL/training attached.
    """
    _require_master(master)
    sem = asyncio.Semaphore(max_concurrency)

    async def one(i: int, text: str) -> Dict[str, Any]:
        async with sem:
            return await run_master_result(
                master, text, thread_id=f"batch-{i}", checkpointer=checkpointer
            )

    return await asyncio.gather(*(one(i, t) for i, t in enumerate(inputs)))
