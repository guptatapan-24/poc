"""Durable checkpointing — resume a run by ``thread_id``.

Wraps LangGraph's savers behind one factory so the agent layer never imports a
specific backend. Resume works across process restarts: rebuild the graph with
the SAME checkpointer + ``thread_id`` and the prior state (messages, step count,
delegations) is restored. Child sub-agent threads (``<parent>/<slug>``) are
checkpointed independently under the same saver.

Backends:
- ``memory`` — default, in-process (``InMemorySaver``); supports sync + async.
- ``sqlite`` — durable single-file (``langgraph-checkpoint-sqlite``, core dep).
  **Sync-only**: use the sync ``Agent.invoke`` path. The async
  ``ainvoke``/``run_master`` path needs an async saver (``memory`` or
  ``postgres``, or an aiosqlite-backed ``AsyncSqliteSaver``).
- ``postgres`` — opt-in extra (``remadk[postgres]``); supports sync + async.
"""

from __future__ import annotations

from typing import Any, Optional


def make_checkpointer(
    backend: str = "memory",
    *,
    path: Optional[str] = None,
    conn_string: Optional[str] = None,
) -> Any:
    """Return a LangGraph checkpointer for ``backend``.

    - ``memory``: ``InMemorySaver()``
    - ``sqlite``: durable file at ``path`` (or in-memory shared connection if None)
    - ``postgres``: ``conn_string`` required; needs the ``postgres`` extra
    """
    backend = (backend or "memory").lower()

    if backend in ("memory", "inmemory", "none"):
        from langgraph.checkpoint.memory import InMemorySaver

        return InMemorySaver()

    if backend == "sqlite":
        import sqlite3

        from langgraph.checkpoint.sqlite import SqliteSaver

        # check_same_thread=False: LangGraph runs sync nodes in a threadpool.
        conn = sqlite3.connect(path or ":memory:", check_same_thread=False)
        saver = SqliteSaver(conn)
        saver.setup()  # create checkpoint tables if absent
        return saver

    if backend == "postgres":
        if not conn_string:
            raise ValueError("postgres checkpointer requires conn_string")
        try:
            from langgraph.checkpoint.postgres import PostgresSaver
        except ImportError as exc:  # pragma: no cover - optional extra
            raise ImportError(
                "postgres checkpointer needs the extra: uv add 'remadk[postgres]'"
            ) from exc
        saver = PostgresSaver.from_conn_string(conn_string)
        if hasattr(saver, "__enter__"):  # from_conn_string returns a context manager
            saver = saver.__enter__()
        saver.setup()
        return saver

    raise ValueError(f"unknown checkpointer backend: {backend!r}")
