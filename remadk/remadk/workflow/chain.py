"""Chain — a deterministic ordered pipeline of agents/callables.

The alternative to an open loop when you want determinism: each step runs once,
its text output feeds the next step's input. A step is either an
:class:`~remadk.agent.base.Agent` (run via its own graph) or a plain
callable/coroutine ``str -> str``. The chain itself never loops; an Agent step's
internal loop is still governed by that agent's own ``mode``/``max_steps``.
"""

from __future__ import annotations

import inspect
from typing import Any, Callable, List, Optional, Union

from ..models.resolver import CredentialResolver
from ..tools.base import ToolContext
from ..agent.base import Agent
from ..agent.result import result_text

Step = Union[Agent, Callable[[str], Any]]


class Chain:
    def __init__(self, steps: List[Step]) -> None:
        if not steps:
            raise ValueError("Chain needs at least one step")
        self.steps = list(steps)

    async def run(
        self,
        user_input: str,
        *,
        thread_id: str = "",
        run_id: str = "",
        resolver: Optional[CredentialResolver] = None,
        ctx: Optional[ToolContext] = None,
    ) -> str:
        """Run every step in order; return the final step's text output."""
        data = user_input
        for i, step in enumerate(self.steps):
            if isinstance(step, Agent):
                state = await step.ainvoke(
                    data,
                    ctx=ToolContext(emit=ctx.emit) if ctx else None,
                    thread_id=f"{thread_id or 'chain'}/{i}",
                    run_id=run_id,
                    default_resolver=resolver,
                )
                data = result_text(state)
            else:
                out = step(data)
                data = await out if inspect.isawaitable(out) else out
        return data
