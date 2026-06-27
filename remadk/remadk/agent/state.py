"""Graph state for the observe->act loop.

Kept minimal: the conversation messages (LangGraph ``add_messages`` reducer) plus
the loop bookkeeping the budget/no-progress guards read. The mutable per-run
:class:`ToolContext` lives in the invoke ``config`` (configurable), not in graph
state, so it is never serialised into a checkpoint.
"""

from __future__ import annotations

from typing import Annotated, Any, Dict, List, TypedDict

from langgraph.graph.message import add_messages


def merge_dict(left: Dict[str, Any], right: Dict[str, Any]) -> Dict[str, Any]:
    """Reducer: accumulate dict entries across steps (right wins on key clash)."""
    out = dict(left or {})
    out.update(right or {})
    return out


class AgentState(TypedDict, total=False):
    messages: Annotated[List[Any], add_messages]
    steps: int          # model round-trips taken
    no_progress: int    # consecutive all-error tool steps
    finished: bool      # a finish tool fired (mirrored from ToolContext)
    pending: bool       # an ask_user tool fired -> pause for HITL
    final_summary: str  # finish summary (state is the source of truth, not ctx)
    pending_question: Any  # the HITL question payload, if any
    reflected: bool     # a self-heal/verify pass has already run (caps it to one)
    # Sub-agent results accumulated across delegation steps (artifact-by-ref).
    delegations: Annotated[Dict[str, Any], merge_dict]
