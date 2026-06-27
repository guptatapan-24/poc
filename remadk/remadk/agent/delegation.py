"""Scoped delegation — ``delegate_to_<name>`` tools.

Each sub-agent is wrapped as a tool. When the parent calls it, the sub-agent runs
with a **scoped context** (the task spec + an optional compressed global summary —
never the parent's full message history → RPC zero-context-cost chaining) in its
OWN fresh :class:`ToolContext`, so no master-history bleed. The result text folds
back as the parent's observation; the full result is stashed by ref in the parent
``ctx.runtime['delegations']`` (artifact-by-path, token-lean).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, List

from ..tools.base import RemTool, ToolContext, ToolResult, tool
from .result import result_text
from .subagent import slug

if TYPE_CHECKING:
    from .base import Agent


def _make_delegate_tool(sub: "Agent") -> RemTool:
    key = slug(sub.name)

    @tool(
        name=f"delegate_to_{key}",
        description=(
            f"Delegate a self-contained task to the '{sub.name}' sub-agent. "
            "Pass a complete task description; the sub-agent does NOT see this "
            "conversation, only the task (and any shared summary)."
        ),
    )
    def _delegate(ctx: ToolContext, task: str) -> ToolResult:
        resolver = ctx.extras.get("default_resolver")
        run_id = ctx.runtime.get("_run_id", "")
        depth = ctx.runtime.get("_depth", 0)
        parent_thread = ctx.runtime.get("_thread_id", "")

        # Scoped context: task + optional compressed global summary only.
        scoped = task
        summary = ctx.runtime.get("global_summary")
        if summary:
            scoped = f"[SHARED CONTEXT]\n{summary}\n\n[YOUR TASK]\n{task}"

        child_ctx = ToolContext(emit=ctx.emit)
        child_ctx.extras["default_resolver"] = resolver
        child_ctx.runtime["_run_id"] = run_id
        child_ctx.runtime["_depth"] = depth + 1
        child_thread = f"{parent_thread or 'root'}/{key}"
        child_ctx.runtime["_thread_id"] = child_thread

        state = sub.invoke(
            scoped,
            ctx=child_ctx,
            thread_id=child_thread,
            run_id=run_id,
            default_resolver=resolver,
            checkpointer=ctx.extras.get("checkpointer"),
        )
        text = result_text(state)
        # Artifact-by-path: full result kept by ref, only a digest inlined.
        ref = ctx.runtime.setdefault("delegations", {})
        ref[key] = {"task": task, "result": text, "steps": state.get("steps", 0)}
        ctx.emit({"type": "delegation", "sub_agent": sub.name, "steps": state.get("steps", 0)})
        return ToolResult.success(f"[{sub.name}] {text}", delegation=key)

    return _delegate


def delegate_tools_for(parent: "Agent") -> List[RemTool]:
    """One ``delegate_to_<name>`` tool per sub-agent of ``parent``."""
    return [_make_delegate_tool(sub) for sub in parent.sub_agents]
