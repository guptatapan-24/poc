"""Default in-memory providers — zero external deps.

- :class:`HashingEmbedder` — a deterministic bag-of-words hashing embedder so
  semantic-ish retrieval works offline (no model/network). Swap a real embedder
  (sentence-transformers / provider embeddings) by passing any :class:`Embedder`.
- :class:`InMemoryEpisodicStore` — vector store with cosine search and a hard
  size cap (oldest-evicted) so episodic memory never grows unbounded.
- :class:`InMemoryKV` — dict-backed long-term KV.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Dict, List, Optional, Tuple

from .base import Embedder, Episode

_TOKEN = re.compile(r"[a-z0-9]+")


class HashingEmbedder:
    """Hash tokens into a fixed-dim L2-normalised vector. Deterministic, dep-free."""

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    def embed(self, text: str) -> List[float]:
        vec = [0.0] * self.dim
        for tok in _TOKEN.findall((text or "").lower()):
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            idx = h % self.dim
            sign = 1.0 if (h >> 8) & 1 else -1.0  # signed hashing reduces collisions
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            return vec
        return [v / norm for v in vec]


def _cosine(a: List[float], b: List[float]) -> float:
    # Both are L2-normalised -> dot product is cosine similarity.
    return sum(x * y for x, y in zip(a, b))


class InMemoryEpisodicStore:
    """Bounded vector store of episodes with semantic search."""

    def __init__(self, *, embedder: Optional[Embedder] = None, max_size: int = 500) -> None:
        self._embedder: Embedder = embedder or HashingEmbedder()
        self._max = max_size
        self._items: List[Tuple[Episode, List[float]]] = []

    def add(self, episode: Episode) -> None:
        vec = self._embedder.embed(f"{episode.goal} {episode.outcome}")
        self._items.append((episode, vec))
        self._prune()

    def _prune(self) -> None:
        # Bounded by recency: keep the most recent ``max_size`` episodes.
        if len(self._items) > self._max:
            self._items = self._items[-self._max :]

    def search(self, query: str, k: int = 3) -> List[Tuple[Episode, float]]:
        if not self._items:
            return []
        qv = self._embedder.embed(query)
        scored = [(ep, _cosine(qv, vec)) for ep, vec in self._items]
        scored.sort(key=lambda t: t[1], reverse=True)
        return scored[:k]

    def all(self) -> List[Episode]:
        return [ep for ep, _ in self._items]

    def __len__(self) -> int:
        return len(self._items)


class InMemoryKV:
    """Dict-backed long-term KV store."""

    def __init__(self) -> None:
        self._d: Dict[str, object] = {}

    def get(self, key: str) -> Optional[object]:
        return self._d.get(key)

    def set(self, key: str, value: object) -> None:
        self._d[key] = value

    def items(self) -> Dict[str, object]:
        return dict(self._d)
