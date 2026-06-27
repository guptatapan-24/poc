"""Vector storage — opt-in episodic backends (Qdrant / Chroma).

Overrides only the **episodic** axis with a real vector store; all other axes
degrade to :class:`LocalStorage`. Qdrant runs locally (``:memory:`` or a URL);
Chroma uses an ephemeral or persistent client. The embedder is RemADK's (default
:class:`HashingEmbedder`, offline) so the same vectors work everywhere — only the
store changes. Missing client libs raise a clear, actionable ImportError.
"""

from __future__ import annotations

import uuid
from typing import Any, List, Optional, Tuple

from ..memory.base import Embedder, Episode
from ..memory.providers import HashingEmbedder
from .local import LocalStorage


class QdrantEpisodicStore:
    """EpisodicProvider backed by Qdrant (local ``:memory:`` or a server URL)."""

    def __init__(
        self,
        *,
        embedder: Optional[Embedder] = None,
        location: str = ":memory:",
        collection: str = "remadk_episodes",
        max_size: int = 500,
    ) -> None:
        try:
            from qdrant_client import QdrantClient
            from qdrant_client.models import Distance, VectorParams
        except ImportError as exc:  # pragma: no cover - optional extra
            raise ImportError("Qdrant episodic store needs: uv add 'remadk[vector]'") from exc
        self._embedder: Embedder = embedder or HashingEmbedder()
        self._dim = len(self._embedder.embed("x"))
        self._max = max_size
        self._collection = collection
        self._client = QdrantClient(location=location)
        if not self._client.collection_exists(collection):
            self._client.create_collection(
                collection, vectors_config=VectorParams(size=self._dim, distance=Distance.COSINE)
            )

    def add(self, episode: Episode) -> None:
        vec = self._embedder.embed(f"{episode.goal} {episode.outcome}")
        from qdrant_client.models import PointStruct

        self._client.upsert(
            self._collection,
            points=[PointStruct(id=uuid.uuid4().hex, vector=vec, payload=episode.__dict__)],
        )

    def search(self, query: str, k: int = 3) -> List[Tuple[Episode, float]]:
        hits = self._client.search(self._collection, self._embedder.embed(query), limit=k)
        return [(Episode(**h.payload), float(h.score)) for h in hits]

    def all(self) -> List[Episode]:
        points, _ = self._client.scroll(self._collection, limit=self._max, with_payload=True)
        return [Episode(**p.payload) for p in points]

    def __len__(self) -> int:
        return self._client.count(self._collection).count


class ChromaEpisodicStore:
    """EpisodicProvider backed by Chroma (ephemeral or persistent)."""

    def __init__(
        self,
        *,
        embedder: Optional[Embedder] = None,
        path: Optional[str] = None,
        collection: str = "remadk_episodes",
        max_size: int = 500,
    ) -> None:
        try:
            import chromadb
        except ImportError as exc:  # pragma: no cover - optional extra
            raise ImportError("Chroma episodic store needs: uv add 'remadk[chroma]'") from exc
        self._embedder: Embedder = embedder or HashingEmbedder()
        self._max = max_size
        client = chromadb.PersistentClient(path=path) if path else chromadb.EphemeralClient()
        self._col = client.get_or_create_collection(collection)

    def add(self, episode: Episode) -> None:
        vec = self._embedder.embed(f"{episode.goal} {episode.outcome}")
        self._col.add(
            ids=[uuid.uuid4().hex],
            embeddings=[vec],
            metadatas=[{k: str(v) for k, v in episode.__dict__.items()}],
            documents=[episode.one_line()],
        )

    def search(self, query: str, k: int = 3) -> List[Tuple[Episode, float]]:
        res = self._col.query(query_embeddings=[self._embedder.embed(query)], n_results=k)
        out: List[Tuple[Episode, float]] = []
        for meta, dist in zip(res.get("metadatas", [[]])[0], res.get("distances", [[]])[0]):
            out.append((Episode(goal=meta.get("goal", ""), outcome=meta.get("outcome", "")), 1.0 - float(dist)))
        return out

    def all(self) -> List[Episode]:
        got = self._col.get()
        return [Episode(goal=m.get("goal", ""), outcome=m.get("outcome", "")) for m in got.get("metadatas", [])]

    def __len__(self) -> int:
        return self._col.count()


class VectorStorage(LocalStorage):
    """LocalStorage with the episodic store swapped for a vector backend."""

    name = "vector"

    def __init__(
        self,
        backend: str = "qdrant",
        path: str = ".remadk",
        **store_kwargs: Any,
    ) -> None:
        super().__init__(path)
        self._backend = backend.lower()
        self._store_kwargs = store_kwargs

    def episodic(self, *, embedder: Any = None, max_size: int = 500) -> Any:
        kw = {"embedder": embedder, "max_size": max_size, **self._store_kwargs}
        if self._backend == "qdrant":
            return QdrantEpisodicStore(**kw)
        if self._backend == "chroma":
            return ChromaEpisodicStore(**kw)
        raise ValueError(f"unknown vector backend: {self._backend!r} (use 'qdrant' or 'chroma')")
