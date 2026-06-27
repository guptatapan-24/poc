"""Postgres storage — opt-in (``remadk[postgres]``).

Overrides only the **checkpointer** axis with a durable Postgres saver; all other
axes degrade to :class:`LocalStorage`, so this composes cleanly (e.g. Postgres
checkpoint + Qdrant episodic + local KV/skills). Requires ``conn_string``; raises
a clear ImportError when the extra is not installed (via ``make_checkpointer``).
"""

from __future__ import annotations

from typing import Any

from .local import LocalStorage


class PostgresStorage(LocalStorage):
    """LocalStorage with the checkpointer swapped for Postgres."""

    name = "postgres"

    def __init__(self, conn_string: str, path: str = ".remadk") -> None:
        super().__init__(path, checkpoint="memory")  # local axes stay local
        if not conn_string:
            raise ValueError("PostgresStorage requires a conn_string")
        self._conn_string = conn_string

    def checkpointer(self) -> Any:
        from ..persistence.checkpoint import make_checkpointer

        return make_checkpointer("postgres", conn_string=self._conn_string)
