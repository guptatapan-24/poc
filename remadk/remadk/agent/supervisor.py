"""Supervisor — parallel fan-out of independent tasks across sub-agents.

The "20-screen-app" shape: many independent tasks dispatched to workers at once.
Each assignment runs its named agent on its own scoped task, in its own
:class:`ToolContext` and child thread, concurrently; results fold back keyed by
agent slug (artifact-by-name, token-lean).

ponytail: built on ``asyncio.gather`` + the existing ``Agent``, not
``langgraph-supervisor`` — independent fan-out needs concurrent execution, not a
second graph framework. Add langgraph-supervisor only if conditional fan-IN
routing (a supervisor that *decides* who runs next) is ever required.
"""

from __future__ import annotations

import asyncio
from typing import Dict, Iterable, List, Optional, Tuple, Union

from ..models.resolver import CredentialResolver
from ..tools.base import ToolContext
from .base import Agent
from .result import result_text
from .subagent import slug

Assignments = Union[Dict[str, str], Iterable[Tuple[str, str]]]


class Supervisor:
    """Runs named sub-agents on independent tasks, concurrently."""

    def __init__(self, agents: List[Agent], *, resolver: Optional[CredentialResolver] = None) -> None:
        self._agents: Dict[str, Agent] = {slug(a.name): a for a in agents}
        self._resolver = resolver

    def names(self) -> List[str]:
        return list(self._agents)

    async def run(
        self,
        assignments: Assignments,
        *,
        thread_id: str = "",
        run_id: str = "",
        ctx: Optional[ToolContext] = None,
    ) -> Dict[str, str]:
        """Dispatch ``{agent_name: task}`` concurrently; return ``{slug: result}``."""
        items = list(assignments.items() if isinstance(assignments, dict) else assignments)
        for name, _ in items:
            if slug(name) not in self._agents:
                raise KeyError(f"no sub-agent named {name!r} (have {self.names()})")

        async def _one(name: str, task: str) -> Tuple[str, str]:
            key = slug(name)
            child = ToolContext(emit=ctx.emit if ctx else (lambda ev: None))
            state = await self._agents[key].ainvoke(
                task,
                ctx=child,
                thread_id=f"{thread_id or 'sup'}/{key}",
                run_id=run_id,
                default_resolver=self._resolver,
            )
            if ctx is not None:
                ctx.emit({"type": "fanout_result", "agent": name, "steps": state.get("steps", 0)})
            return key, result_text(state)

        results = await asyncio.gather(*(_one(n, t) for n, t in items))
        return dict(results)
