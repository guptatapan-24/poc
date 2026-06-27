"""Reflection / self-heal — an optional verify node on the path to END.

When an agent has ``reflection=True``, the first time the loop would terminate
(a plain answer, or a ``finish`` call) it is routed through a ``verify`` node
instead. The node injects one review instruction and hands control back to the
agent for a single corrective pass — emergent self-heal expressed as a graph
cycle. A ``reflected`` flag in state caps it to exactly one pass, so it can never
loop. Off by default, per-agent.
"""

from __future__ import annotations

from typing import Any, Dict

from langchain_core.messages import HumanMessage

from ..observability.otel import Tracer, get_tracer
from .loop import RUN_ID_KEY, _ctx_from_config

REVIEW_INSTRUCTION = (
    "Review the result you just produced for correctness and completeness. "
    "If anything is wrong, missing, or unverified, fix it now (use a tool, or "
    "call finish with the corrected result). If it is already correct and "
    "complete, call finish to confirm."
)


class ReflectionNode:
    """The ``verify`` node: emit a review nudge once, then return to the agent."""

    def __init__(self, name: str, tracer: Tracer | None = None) -> None:
        self.name = name
        self._tracer = tracer or get_tracer()

    def node(self, state: Dict[str, Any], config=None) -> Dict[str, Any]:
        run_id = (config or {}).get("configurable", {}).get(RUN_ID_KEY, "")
        ctx = _ctx_from_config(config)
        with self._tracer.span(
            f"reflect:{self.name}", kind="reflection", run_id=run_id, agent=self.name
        ):
            ctx.emit({"type": "reflection", "agent": self.name})
        # A fresh corrective pass: the agent may have already set finished=True;
        # clear it so the review turn is honoured and a re-finish updates it.
        return {"messages": [HumanMessage(content=REVIEW_INSTRUCTION)], "reflected": True, "finished": False}
