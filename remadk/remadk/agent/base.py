"""``Agent`` — the sub-agent building block.

An ``Agent`` is a config-driven worker: its own tools, its own model level, its
own loop behaviour, optionally its own nested sub-agents. Constructing one does
**not** start a runtime — only a :class:`~remadk.agent.master.Master` is a root
(single-root invariant, enforced in ``runner.run_master``).

The model may be supplied directly (a LangChain ``BaseChatModel`` — handy for
tests with the fake model) or resolved lazily from a
:class:`~remadk.models.resolver.CredentialResolver` + level.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, List, Optional

from langchain_core.messages import HumanMessage, SystemMessage

from ..config.models import LoopConfig, LoopMode, ModelLevel
from ..metrics.usage import UsageMetrics, get_metrics
from ..models.factory import build_chat_model
from ..models.resolver import CredentialResolver
from ..observability.otel import Tracer, get_tracer
from ..tools.base import RemTool, ToolContext
from ..tools.builtin import builtin_tools
from ..tools.registry import ToolRegistry
from .loop import RUN_ID_KEY, GraphLoop
from .result import result_text

if TYPE_CHECKING:
    from ..memory.learning import LearningLoop
    from ..memory.long_term import LongTermMemory
    from ..memory.short_term import ShortTermMemory
    from ..skills.autogen import SkillAutogen
    from ..skills.registry import SkillRegistry


class Agent:
    """A sub-agent. Not a root — cannot be passed to ``run_master``."""

    is_root: bool = False

    def __init__(
        self,
        name: str,
        *,
        tools: Optional[List[RemTool]] = None,
        sub_agents: Optional[List["Agent"]] = None,
        system_prompt: str = "",
        model: Any = None,
        resolver: Optional[CredentialResolver] = None,
        level: Optional[ModelLevel] = None,
        mode: LoopMode = "loop",
        max_steps: int = 24,
        reflection: bool = False,
        learning: Optional["LearningLoop"] = None,
        long_term: Optional["LongTermMemory"] = None,
        short_term: Optional["ShortTermMemory"] = None,
        skills: Optional["SkillRegistry"] = None,
        autogen: Optional["SkillAutogen"] = None,
        checkpointer: Any = None,
        storage: Any = None,
        tracer: Optional[Tracer] = None,
        metrics: Optional[UsageMetrics] = None,
    ) -> None:
        self.name = name
        self.storage = storage
        # A storage provider supplies the checkpointer when one isn't passed.
        if checkpointer is None and storage is not None:
            checkpointer = storage.checkpointer()
        self.checkpointer = checkpointer
        self.system_prompt = system_prompt
        self.sub_agents = list(sub_agents or [])
        self._explicit_model = model
        self._resolver = resolver
        self._level = level
        self.reflection = reflection
        self.learning = learning
        self.long_term = long_term
        self.short_term = short_term
        self.skills = skills
        self.autogen = autogen
        self.loop = LoopConfig(mode=mode, max_steps=max_steps)
        self._tracer = tracer or get_tracer()
        self._metrics = metrics or get_metrics()

        # Registry = builtin loop-control tools + user tools. Delegation tools for
        # sub-agents are added by build_registry() to avoid an import cycle.
        self._user_tools: List[RemTool] = list(tools or [])

    # --- composition -------------------------------------------------------
    def add_tools(self, tools: List[RemTool]) -> "Agent":
        """Append tools (used by ``remtools.register_remtools`` and delegation)."""
        self._user_tools.extend(tools)
        return self

    def build_registry(self) -> ToolRegistry:
        reg = ToolRegistry(builtin_tools())
        reg.add_many(self._user_tools)
        if self.skills is not None and len(self.skills):
            from ..skills.tools import use_skill_tool

            reg.register(use_skill_tool(self.skills))
        if self.sub_agents:
            # Lazy import: delegation depends on Agent.
            from .delegation import delegate_tools_for

            reg.add_many(delegate_tools_for(self))
        return reg

    # --- model -------------------------------------------------------------
    def resolve_model(self, default_resolver: Optional[CredentialResolver] = None) -> Any:
        if self._explicit_model is not None:
            return self._explicit_model
        resolver = self._resolver or default_resolver
        if resolver is None:
            raise ValueError(
                f"Agent {self.name!r} has no model: pass model=..., resolver=..., "
                "or run under a Master that provides one."
            )
        return build_chat_model(resolver.resolve(self._level))

    # --- graph -------------------------------------------------------------
    def build_graph(
        self,
        *,
        checkpointer: Any = None,
        default_resolver: Optional[CredentialResolver] = None,
    ) -> Any:
        loop = GraphLoop(
            name=self.name,
            model=self.resolve_model(default_resolver),
            registry=self.build_registry(),
            loop=self.loop,
            reflection=self.reflection,
            tracer=self._tracer,
            metrics=self._metrics,
        )
        return loop.build(checkpointer=checkpointer)

    @staticmethod
    def _goal_of(user_input: str | List[Any]) -> str:
        if isinstance(user_input, str):
            return user_input
        for m in reversed(user_input):
            if getattr(m, "type", None) == "human" or m.__class__.__name__ == "HumanMessage":
                c = getattr(m, "content", "")
                if isinstance(c, str):
                    return c
        return ""

    def _seed_messages(self, user_input: str | List[Any]) -> List[Any]:
        msgs: List[Any] = []
        if self.system_prompt:
            msgs.append(SystemMessage(content=self.system_prompt))
        # Memory injection: known facts + learned guidance from similar past tasks.
        goal = self._goal_of(user_input)
        if self.long_term is not None:
            block = self.long_term.as_prompt_block()
            if block:
                msgs.append(SystemMessage(content=block))
        if self.learning is not None and goal:
            guidance = self.learning.guidance(goal)
            if guidance:
                msgs.append(SystemMessage(content=guidance))
        if self.skills is not None:
            catalog = self.skills.catalog()
            if catalog:
                msgs.append(SystemMessage(content=catalog))
        if isinstance(user_input, str):
            msgs.append(HumanMessage(content=user_input))
        else:
            msgs.extend(user_input)
        if self.short_term is not None:
            msgs = self.short_term.manage(msgs)
        return msgs

    def _post_learn(self, state: dict, goal: str) -> None:
        """Write-after: record the episode (learning) + maybe distil a skill."""
        if not goal or (self.learning is None and self.autogen is None):
            return
        tools_used = sorted(
            {
                tc.get("name", "")
                for m in state.get("messages", [])
                for tc in (getattr(m, "tool_calls", None) or [])
            }
        )
        tools_used = [t for t in tools_used if t]
        outcome = result_text(state)
        success = bool(state.get("finished")) or not state.get("pending")
        steps = state.get("steps", 0)
        if self.learning is not None:
            self.learning.record(
                goal, outcome=outcome, success=success, steps=steps, tools_used=tools_used
            )
        # Auto-skill-gen: distil a reusable playbook from a successful complex run.
        if self.autogen is not None and self.skills is not None and success:
            from ..memory.base import Episode

            ep = Episode(
                goal=goal, outcome=outcome, success=success, steps=steps, tools_used=tools_used
            )
            try:
                self.autogen.maybe_generate(ep, self.skills)
            except Exception:  # noqa: BLE001 — distillation never breaks a run
                pass

    def _config(self, ctx: ToolContext, thread_id: str, run_id: str) -> dict:
        ctx.extras.setdefault("default_resolver", self._resolver)
        ctx.runtime.setdefault("_run_id", run_id)
        return {
            "configurable": {
                "thread_id": thread_id or self.name,
                RUN_ID_KEY: run_id,
                "remadk_ctx": ctx,
            },
            "recursion_limit": max(4, self.loop.max_steps * 2 + 2),
        }

    def _seed_state(self, user_input: str | List[Any]) -> dict:
        return {"messages": self._seed_messages(user_input), "steps": 0, "no_progress": 0}

    async def ainvoke(
        self,
        user_input: str | List[Any],
        *,
        ctx: Optional[ToolContext] = None,
        thread_id: str = "",
        run_id: str = "",
        checkpointer: Any = None,
        default_resolver: Optional[CredentialResolver] = None,
    ) -> dict:
        """Run this agent to completion (async); return the final graph state.

        Standalone use is for leaf execution (e.g. a delegated sub-agent). The
        single-root invariant is enforced at the ``run_master`` entrypoint.
        """
        ctx = ctx or ToolContext()
        if default_resolver is not None:
            ctx.extras["default_resolver"] = default_resolver
        cp = checkpointer if checkpointer is not None else self.checkpointer
        if cp is not None:
            ctx.extras["checkpointer"] = cp  # shared down to delegated child threads
        graph = self.build_graph(checkpointer=cp, default_resolver=default_resolver)
        config = self._config(ctx, thread_id, run_id)
        with self._tracer.span(f"run:{self.name}", kind="run", run_id=run_id) as sp:
            state = await graph.ainvoke(self._seed_state(user_input), config=config)
            sp.set(steps=state.get("steps", 0))
        self._post_learn(state, self._goal_of(user_input))
        return state

    def invoke(
        self,
        user_input: str | List[Any],
        *,
        ctx: Optional[ToolContext] = None,
        thread_id: str = "",
        run_id: str = "",
        checkpointer: Any = None,
        default_resolver: Optional[CredentialResolver] = None,
    ) -> dict:
        """Synchronous run — used when a delegation tool drives a sub-agent."""
        ctx = ctx or ToolContext()
        if default_resolver is not None:
            ctx.extras["default_resolver"] = default_resolver
        cp = checkpointer if checkpointer is not None else self.checkpointer
        if cp is not None:
            ctx.extras["checkpointer"] = cp  # shared down to delegated child threads
        graph = self.build_graph(checkpointer=cp, default_resolver=default_resolver)
        config = self._config(ctx, thread_id, run_id)
        with self._tracer.span(f"run:{self.name}", kind="run", run_id=run_id) as sp:
            state = graph.invoke(self._seed_state(user_input), config=config)
            sp.set(steps=state.get("steps", 0))
        self._post_learn(state, self._goal_of(user_input))
        return state
