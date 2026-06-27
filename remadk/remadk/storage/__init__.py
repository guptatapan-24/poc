"""Pluggable storage — one provider for all persistence, backends swappable.

``local`` (default) needs zero external services. ``postgres`` / ``vector`` /
``redis`` are opt-in single-axis overrides; :class:`CompositeStorage` mixes them
(e.g. Postgres checkpoint + Qdrant episodic + local KV/skills).
"""

from __future__ import annotations

from typing import Any

from .base import StorageProvider
from .composite import CompositeStorage
from .local import DirSkillRegistry, FileKV, LocalStorage


def make_storage(kind: str = "local", **kwargs: Any) -> StorageProvider:
    """Build a :class:`StorageProvider` for ``kind``.

    - ``local`` / ``memory`` — :class:`LocalStorage` (SQLite + filesystem)
    - ``postgres`` — :class:`~remadk.storage.postgres.PostgresStorage` (needs ``conn_string``)
    - ``vector`` — :class:`~remadk.storage.vector.VectorStorage` (qdrant/chroma)
    - ``redis`` — :class:`~remadk.storage.redis.RedisStorage`
    """
    kind = (kind or "local").lower()
    if kind in ("local", "memory"):
        if kind == "memory":
            kwargs.setdefault("checkpoint", "memory")
        return LocalStorage(**kwargs)
    if kind == "postgres":
        from .postgres import PostgresStorage

        return PostgresStorage(**kwargs)
    if kind == "vector":
        from .vector import VectorStorage

        return VectorStorage(**kwargs)
    if kind == "redis":
        from .redis import RedisStorage

        return RedisStorage(**kwargs)
    raise ValueError(f"unknown storage backend: {kind!r}")


__all__ = [
    "StorageProvider",
    "LocalStorage",
    "CompositeStorage",
    "FileKV",
    "DirSkillRegistry",
    "make_storage",
]
