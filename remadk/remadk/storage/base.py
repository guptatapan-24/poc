"""Pluggable storage — one provider unifying ALL persistence.

A :class:`StorageProvider` is the single seam behind every durable subsystem:
the LangGraph **checkpointer**, the **episodic** vector store, **long-term KV**,
**activity records**, the **event-replay** sink, and the **skill library**. Pick a
backend (or compose several) and every subsystem persists through it — no forced
database, everything degrades to ``local`` (SQLite + filesystem + in-memory) with
zero external services.

Each axis is an independent factory method so backends are **mixable** — e.g. a
Postgres checkpointer with a Qdrant episodic store and otherwise-local KV/skills
(see :class:`~remadk.storage.composite.CompositeStorage`). The protocol is the
contract; :class:`~remadk.storage.local.LocalStorage` is the reference (and
default) implementation that every other backend overrides one method at a time.
"""

from __future__ import annotations

from typing import Any, Optional, Protocol, runtime_checkable

from ..activity.records import ActivityLog
from ..memory.base import EpisodicProvider, KVProvider
from ..skills.registry import SkillRegistry
from ..streaming.events import EventSink


@runtime_checkable
class StorageProvider(Protocol):
    """Unified persistence factory. Each method yields one subsystem's backend."""

    name: str

    def checkpointer(self) -> Any: ...

    def kv(self) -> KVProvider: ...

    def episodic(self, *, embedder: Any = None, max_size: int = 500) -> EpisodicProvider: ...

    def activity_log(self) -> ActivityLog: ...

    def event_sink(self) -> EventSink: ...

    def skills(self) -> SkillRegistry: ...
