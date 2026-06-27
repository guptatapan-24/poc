"""Composite storage — mix backends per axis.

Wraps a base :class:`StorageProvider` and overrides individual axes, so you can
run e.g. a Postgres **checkpointer** + a Qdrant **episodic** store while KV,
activity, events and skills stay local — with no change to any subsystem that
consumes the provider. Each override is either a ready instance (for the
singleton axes: checkpointer / kv / activity_log / event_sink / skills) or a
factory callable for the parameterised ``episodic`` axis.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from ..activity.records import ActivityLog
from ..memory.base import EpisodicProvider, KVProvider
from ..skills.registry import SkillRegistry
from ..streaming.events import EventSink
from .local import LocalStorage


class CompositeStorage:
    """A :class:`StorageProvider` delegating to ``base`` except where overridden."""

    name = "composite"

    def __init__(
        self,
        base: Any = None,
        *,
        checkpointer: Any = None,
        kv: Optional[KVProvider] = None,
        episodic_factory: Optional[Callable[..., EpisodicProvider]] = None,
        activity_log: Optional[ActivityLog] = None,
        event_sink: Optional[EventSink] = None,
        skills: Optional[SkillRegistry] = None,
    ) -> None:
        self._base = base if base is not None else LocalStorage()
        self._checkpointer = checkpointer
        self._kv = kv
        self._episodic_factory = episodic_factory
        self._activity_log = activity_log
        self._event_sink = event_sink
        self._skills = skills

    def checkpointer(self) -> Any:
        return self._checkpointer if self._checkpointer is not None else self._base.checkpointer()

    def kv(self) -> KVProvider:
        return self._kv if self._kv is not None else self._base.kv()

    def episodic(self, *, embedder: Any = None, max_size: int = 500) -> EpisodicProvider:
        if self._episodic_factory is not None:
            return self._episodic_factory(embedder=embedder, max_size=max_size)
        return self._base.episodic(embedder=embedder, max_size=max_size)

    def activity_log(self) -> ActivityLog:
        return self._activity_log if self._activity_log is not None else self._base.activity_log()

    def event_sink(self) -> EventSink:
        return self._event_sink if self._event_sink is not None else self._base.event_sink()

    def skills(self) -> SkillRegistry:
        return self._skills if self._skills is not None else self._base.skills()
