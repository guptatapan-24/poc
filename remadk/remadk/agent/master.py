"""``Master`` — the single root orchestrator.

Only a ``Master`` is a top-level runtime (single-root invariant, enforced in
``runner.run_master``). It owns the root checkpoint thread, the root OTel span and
the ``SubAgentRegistry``; its tools are delegation + loop-control (it never does
leaf work itself). Each sub-agent runs its own graph with its own tools, own child
thread and own nested span via the ``delegate_to_<name>`` path.

Construct directly or from a validated :class:`RemADKConfig` via
:meth:`Master.from_config`.
"""

from __future__ import annotations

from typing import Any, List, Optional

from ..config.models import FeatureFlags, RemADKConfig
from ..models.resolver import ConfigResolver, CredentialResolver
from ..tools.base import RemTool, ToolContext
from .base import Agent
from .subagent import SubAgentRegistry


class Master(Agent):
    """The one root. ``Agent`` instances are sub-agents under it."""

    is_root: bool = True

    def __init__(
        self,
        name: str,
        *,
        sub_agents: Optional[List[Agent]] = None,
        tools: Optional[List[RemTool]] = None,
        system_prompt: str = "",
        model: Any = None,
        resolver: Optional[CredentialResolver] = None,
        mode: str = "loop",
        max_steps: int = 24,
        reflection: bool = False,
        features: Optional[FeatureFlags] = None,
        # Convenience flags (mirrored into FeatureFlags when given individually).
        vision_supported: bool = False,
        allow_background: bool = False,
        a2a: bool = False,
        memory: str = "short",
        learning: Any = None,
        long_term: Any = None,
        short_term: Any = None,
        skills: Any = None,
        autogen: Any = None,
        checkpointer: Any = None,
        storage: Any = None,
    ) -> None:
        super().__init__(
            name,
            tools=tools,
            sub_agents=sub_agents,
            system_prompt=system_prompt,
            model=model,
            resolver=resolver,
            mode=mode,  # type: ignore[arg-type]
            max_steps=max_steps,
            reflection=reflection,
            learning=learning,
            long_term=long_term,
            short_term=short_term,
            skills=skills,
            autogen=autogen,
            checkpointer=checkpointer,
            storage=storage,
        )
        self.registry = SubAgentRegistry(self.sub_agents)
        self.features = features or FeatureFlags(
            vision_supported=vision_supported,
            allow_background=allow_background,
            a2a=a2a,
        )
        self.memory_kind = memory

    @classmethod
    def from_config(
        cls,
        cfg: RemADKConfig,
        *,
        name: str = "master",
        sub_agents: Optional[List[Agent]] = None,
        tools: Optional[List[RemTool]] = None,
        model: Any = None,
        system_prompt: str = "",
    ) -> "Master":
        """Build a Master wired from a validated config (credentials/loop/features/storage)."""
        resolver = ConfigResolver(cfg.credentials)
        storage = None
        if cfg.storage is not None:
            from ..storage import make_storage

            kw: dict = {"path": cfg.storage.path}
            if cfg.storage.url:
                kw["conn_string"] = cfg.storage.url
            try:
                storage = make_storage(cfg.storage.backend, **kw)
            except Exception:  # noqa: BLE001 — bad/absent backend extra -> stay checkpointer-less
                storage = None
        return cls(
            name,
            sub_agents=sub_agents,
            tools=tools,
            model=model,
            system_prompt=system_prompt,
            resolver=resolver,
            mode=cfg.loop.mode,
            max_steps=cfg.loop.max_steps,
            reflection=cfg.features.reflection,
            features=cfg.features,
            memory=cfg.memory.kind,
            storage=storage,
        )

    def seed_runtime(self, ctx: ToolContext, *, thread_id: str, global_summary: str = "") -> None:
        """Prime the root ctx so delegation can build child threads + scoped context."""
        ctx.runtime["_thread_id"] = thread_id
        if global_summary:
            ctx.runtime["global_summary"] = global_summary
        ctx.extras.setdefault("default_resolver", self._resolver)
