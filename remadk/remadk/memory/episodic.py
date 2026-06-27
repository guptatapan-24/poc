"""Episodic memory — timestamped task records + semantic retrieval."""

from __future__ import annotations

from typing import List, Optional, Tuple

from .base import Episode, EpisodicProvider
from .providers import InMemoryEpisodicStore


class EpisodicMemory:
    """Record what was attempted and how it went; retrieve similar past tasks."""

    def __init__(self, provider: Optional[EpisodicProvider] = None) -> None:
        # NB: an empty store is falsy (``__len__``==0) so use ``is None``, not ``or``.
        self._store: EpisodicProvider = (
            provider if provider is not None else InMemoryEpisodicStore()
        )

    def record(
        self,
        goal: str,
        *,
        outcome: str = "",
        success: bool = True,
        steps: int = 0,
        tools_used: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
    ) -> Episode:
        ep = Episode(
            goal=goal,
            outcome=outcome,
            success=success,
            steps=steps,
            tools_used=list(tools_used or []),
            tags=list(tags or []),
        )
        self._store.add(ep)
        return ep

    def retrieve(self, goal: str, k: int = 3) -> List[Tuple[Episode, float]]:
        return self._store.search(goal, k=k)

    def __len__(self) -> int:
        return len(self._store)
