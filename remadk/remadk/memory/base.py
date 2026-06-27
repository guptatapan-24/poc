"""Memory contracts — episode record + pluggable provider protocols.

The 3-layer memory (short / long / episodic) and the learning loop are built on
these small protocols so backends swap freely (in-memory default; Chroma/Qdrant
as extras) with no hard external dependency in core.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol, Tuple, runtime_checkable


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Episode:
    """A timestamped task record for episodic memory / the learning loop."""

    goal: str
    outcome: str = ""
    success: bool = True
    steps: int = 0
    tools_used: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: str = field(default_factory=_now_iso)

    def one_line(self) -> str:
        mark = "ok" if self.success else "FAILED"
        tail = f" -> {self.outcome}" if self.outcome else ""
        return f"[{mark}] {self.goal}{tail}"


@runtime_checkable
class Embedder(Protocol):
    """Text -> fixed-length vector (L2-normalised so dot == cosine)."""

    def embed(self, text: str) -> List[float]: ...


@runtime_checkable
class EpisodicProvider(Protocol):
    """Vector store of episodes with semantic retrieval + a bound on size."""

    def add(self, episode: Episode) -> None: ...

    def search(self, query: str, k: int = 3) -> List[Tuple[Episode, float]]: ...

    def all(self) -> List[Episode]: ...

    def __len__(self) -> int: ...


@runtime_checkable
class KVProvider(Protocol):
    """Persistent key-value facts/preferences (long-term memory)."""

    def get(self, key: str) -> Optional[Any]: ...

    def set(self, key: str, value: Any) -> None: ...

    def items(self) -> Dict[str, Any]: ...
