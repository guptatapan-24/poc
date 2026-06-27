"""The observe->act->observe cycle as a LangGraph ``StateGraph``.

Built ON LangGraph: an ``agent`` node (model round-trip, tools bound) and a
``tools`` node (execute the requested RemTools against the run's
:class:`ToolContext`), wired by conditional edges. Budgets and a no-progress
guard make termination guaranteed:

- ``mode="loop"`` — agentic cycle, hard-capped by ``max_steps``/``loop_call_cap``.
- ``mode="single_shot"`` — one model turn -> run tools once -> END (no loop-back);
  used for classifier/formatter/extractor sub-agents (zero loop risk).

Every model round-trip and every tool call opens its own observability span and
records a usage metric, so passes AND failures are fully retraceable (plan §4j).
"""

from __future__ import annotations

import time
from typing import Any, Dict, List

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from ..config.models import LoopConfig
from ..metrics.usage import UsageMetrics, get_metrics
from ..observability.otel import Tracer, get_tracer
from ..tools.base import ToolContext
from ..tools.registry import ToolRegistry
from .state import AgentState

# Config keys the runner injects into ``config["configurable"]``.
CTX_KEY = "remadk_ctx"
RUN_ID_KEY = "remadk_run_id"


def _merge_system(messages: List[Any]) -> List[Any]:
    """Collapse multiple SystemMessages into one leading message.

    Delegation can leave a sub-agent with >1 SystemMessage (its own prompt plus
    inherited context); Anthropic rejects "multiple non-consecutive system
    messages". Merge them (content order preserved) ahead of the rest; a no-op
    when there's 0 or 1 system message.
    """
    sys_parts = [
        m.content if isinstance(m.content, str) else str(m.content)
        for m in messages
        if isinstance(m, SystemMessage)
    ]
    if len(sys_parts) <= 1:
        return messages
    rest = [m for m in messages if not isinstance(m, SystemMessage)]
    merged = SystemMessage(content="\n\n".join(p for p in sys_parts if p))
    return [merged, *rest]


def _ctx_from_config(config) -> ToolContext:
    cfg = (config or {}).get("configurable", {}) if config else {}
    ctx = cfg.get(CTX_KEY)
    return ctx if isinstance(ctx, ToolContext) else ToolContext()


def _tokens_of(ai: AIMessage) -> int:
    um = getattr(ai, "usage_metadata", None)
    if isinstance(um, dict):
        return int(um.get("total_tokens") or 0)
    return 0


class GraphLoop:
    """Builds and compiles the loop graph for one agent."""

    def __init__(
        self,
        *,
        name: str,
        model: Any,
        registry: ToolRegistry,
        loop: LoopConfig,
        reflection: bool = False,
        tracer: Tracer | None = None,
        metrics: UsageMetrics | None = None,
    ) -> None:
        self.name = name
        self._model = model
        self._registry = registry
        self._loop = loop
        self._reflection = reflection
        self._tracer = tracer or get_tracer()
        self._metrics = metrics or get_metrics()

    # --- nodes -------------------------------------------------------------
    def _agent_node(self, state: AgentState, config=None) -> Dict[str, Any]:
        run_id = (config or {}).get("configurable", {}).get(RUN_ID_KEY, "")
        ctx = _ctx_from_config(config)
        schemas = self._registry.openai_schemas()
        model = self._model.bind_tools(schemas) if schemas else self._model
        with self._tracer.span(
            f"agent:{self.name}", kind="llm", run_id=run_id, agent=self.name
        ) as sp:
            t0 = time.perf_counter()
            ai = model.invoke(_merge_system(state["messages"]))
            dt = (time.perf_counter() - t0) * 1000.0
            tokens = _tokens_of(ai)
            n_calls = len(getattr(ai, "tool_calls", []) or [])
            sp.set(tool_calls=n_calls, tokens=tokens)
            self._metrics.record("llm", self.name, ok=True, latency_ms=dt, tokens=tokens)
        ctx.emit({"type": "llm_turn", "agent": self.name, "tokens": tokens, "tool_calls": n_calls})
        return {"messages": [ai], "steps": state.get("steps", 0) + 1}

    def _tools_node(self, state: AgentState, config=None) -> Dict[str, Any]:
        run_id = (config or {}).get("configurable", {}).get(RUN_ID_KEY, "")
        ctx = _ctx_from_config(config)
        last = state["messages"][-1]
        calls = list(getattr(last, "tool_calls", []) or [])
        out: List[ToolMessage] = []
        any_ok = False
        for call in calls:
            name = call.get("name", "")
            args = call.get("args", {}) or {}
            call_id = call.get("id") or name
            tool = self._registry.get(name)
            with self._tracer.span(
                f"tool:{name}", kind="tool", run_id=run_id, args=args
            ) as sp:
                if tool is None:
                    res_content = f"Unknown tool: {name}"
                    ok = False
                else:
                    t0 = time.perf_counter()
                    result = tool.invoke(ctx, args)
                    dt = (time.perf_counter() - t0) * 1000.0
                    res_content = result.content
                    ok = result.ok
                    self._metrics.record("tool", name, ok=ok, latency_ms=dt)
                sp.set(ok=ok)
                any_ok = any_ok or ok
            ctx.emit({"type": "tool_result", "tool": name, "ok": ok})
            out.append(ToolMessage(content=res_content, tool_call_id=call_id, name=name))
        # No-progress: a tool step where every call errored.
        np = 0 if any_ok else state.get("no_progress", 0) + 1
        # Mirror loop-control signals from ctx into STATE — conditional edge
        # functions don't receive ``config`` (hence no ctx), so the guard reads
        # these flags off the state instead.
        delta: Dict[str, Any] = {
            "messages": out,
            "no_progress": np,
            "finished": bool(ctx.finished),
            "pending": ctx.pending_question is not None,
            "final_summary": ctx.final_summary,
            "pending_question": ctx.pending_question,
        }
        # Harvest delegation results from the live ctx (same object as the tools
        # just ran against) and lift them into state, which DOES cross the graph
        # boundary back to the caller.
        delegated = ctx.runtime.get("delegations")
        if delegated:
            delta["delegations"] = dict(delegated)
        return delta

    # --- edges -------------------------------------------------------------
    def _reflect_or(self, state: AgentState, natural: str) -> str:
        """Route a natural completion through one verify pass, if enabled."""
        if self._reflection and self._loop.mode != "single_shot" and not state.get("reflected"):
            return "verify"
        return natural

    def _after_agent(self, state: AgentState) -> str:
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None):
            return "tools"
        return self._reflect_or(state, END)  # plain answer -> done (maybe verify first)

    def _after_tools(self, state: AgentState) -> str:
        if state.get("pending"):
            return END  # HITL pause is never self-reviewed
        if state.get("finished"):
            return self._reflect_or(state, END)
        if self._loop.mode == "single_shot":
            return END  # one turn + one tool batch, never loop back
        if state.get("steps", 0) >= self._loop.max_steps:
            return END
        if state.get("steps", 0) >= self._loop.loop_call_cap:
            return END
        if state.get("no_progress", 0) >= self._loop.no_progress_limit:
            return END
        return "agent"

    def build(self, checkpointer: Any = None) -> Any:
        if self._loop.mode == "chain":
            raise ValueError(
                "mode='chain' is run by remadk.workflow.Chain / WorkflowGraph, "
                "not by the agent loop / run_master."
            )
        g = StateGraph(AgentState)
        g.add_node("agent", self._agent_node)
        g.add_node("tools", self._tools_node)
        g.add_edge(START, "agent")
        agent_dest = {"tools": "tools", END: END}
        tools_dest = {"agent": "agent", END: END}
        if self._reflection:
            from .reflection import ReflectionNode  # lazy: avoids loop<->reflection cycle

            g.add_node("verify", ReflectionNode(self.name, self._tracer).node)
            g.add_edge("verify", "agent")
            agent_dest["verify"] = "verify"
            tools_dest["verify"] = "verify"
        g.add_conditional_edges("agent", self._after_agent, agent_dest)
        g.add_conditional_edges("tools", self._after_tools, tools_dest)
        return g.compile(checkpointer=checkpointer)
