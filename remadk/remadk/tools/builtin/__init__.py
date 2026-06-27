"""Built-in generic tools — present on every agent.

These steer the loop (``finish``/``ask_user``) or report progress (``status``).
Heavy/abusable capabilities live in the separate, opt-in RemTools package.
"""

from __future__ import annotations

from ..base import RemTool, ToolContext, ToolResult, tool


@tool(
    name="finish",
    description="End the run and return the final answer/summary to the caller.",
)
def finish(ctx: ToolContext, summary: str) -> ToolResult:
    ctx.finished = True
    ctx.final_summary = summary
    return ToolResult.success(summary, finished=True)


@tool(
    name="ask_user",
    description="Pause and ask the user one clarifying question (HITL gate).",
)
def ask_user(ctx: ToolContext, question: str) -> ToolResult:
    ctx.pending_question = {"question": question}
    return ToolResult.success(f"Asked user: {question}", pending_question=True)


@tool(name="status", description="Emit a short progress note (no side effects).")
def status(ctx: ToolContext, note: str) -> ToolResult:
    ctx.emit({"type": "status", "note": note})
    return ToolResult.success("noted")


def builtin_tools() -> list[RemTool]:
    """The default tool set every agent starts with."""
    return [finish, ask_user, status]


__all__ = ["finish", "ask_user", "status", "builtin_tools"]
