"""WorkflowGraph — a deterministic sub-agent DAG.

Nodes declare dependencies; the graph runs them in dependency order, executing
each ready layer concurrently. A node's input is the user input (roots) or its
dependencies' outputs joined by name. Deterministic — no agent-driven looping at
the graph level — for when you want a fixed pipeline of agents instead of an open
Master. A node is an :class:`~remadk.agent.base.Agent` or a callable ``str -> str``.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from ..models.resolver import CredentialResolver
from ..agent.base import Agent
from ..agent.result import result_text

Node = Union[Agent, Callable[[str], Any]]


class WorkflowGraph:
    def __init__(self) -> None:
        self._nodes: Dict[str, Tuple[Node, Tuple[str, ...]]] = {}

    def add(self, name: str, node: Node, *, deps: Tuple[str, ...] | List[str] = ()) -> "WorkflowGraph":
        if name in self._nodes:
            raise ValueError(f"duplicate node {name!r}")
        self._nodes[name] = (node, tuple(deps))
        return self

    async def run(
        self,
        user_input: str,
        *,
        thread_id: str = "",
        run_id: str = "",
        resolver: Optional[CredentialResolver] = None,
    ) -> Dict[str, str]:
        """Execute the DAG; return ``{node_name: output}`` for every node."""
        for name, (_, deps) in self._nodes.items():
            for d in deps:
                if d not in self._nodes:
                    raise ValueError(f"node {name!r} depends on unknown node {d!r}")

        results: Dict[str, str] = {}
        done: set[str] = set()
        pending = dict(self._nodes)

        async def _one(name: str) -> Tuple[str, str]:
            node, deps = self._nodes[name]
            inp = user_input if not deps else "\n\n".join(f"[{d}]\n{results[d]}" for d in deps)
            if isinstance(node, Agent):
                state = await node.ainvoke(
                    inp,
                    thread_id=f"{thread_id or 'wf'}/{name}",
                    run_id=run_id,
                    default_resolver=resolver,
                )
                return name, result_text(state)
            out = node(inp)
            return name, (await out if inspect.isawaitable(out) else out)

        while pending:
            ready = [n for n, (_, deps) in pending.items() if all(d in done for d in deps)]
            if not ready:
                raise ValueError(f"cycle or unreachable nodes: {list(pending)}")
            for name, out in await asyncio.gather(*(_one(n) for n in ready)):
                results[name] = out
                done.add(name)
                pending.pop(name)
        return results
