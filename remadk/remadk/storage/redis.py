"""Redis storage — opt-in (``remadk[redis]``).

Overrides the **KV** and **event-sink** axes with Redis-backed implementations
(durable facts + a cross-process event fan-out buffer); other axes degrade to
:class:`LocalStorage`. Missing ``redis`` raises a clear, actionable ImportError.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from ..memory.base import KVProvider
from ..streaming.events import Event, EventSink
from .local import LocalStorage


def _redis_from(url: str) -> Any:
    try:
        import redis
    except ImportError as exc:  # pragma: no cover - optional extra
        raise ImportError("Redis storage needs: uv add 'remadk[redis]'") from exc
    return redis.Redis.from_url(url, decode_responses=True)


class RedisKV:
    """Long-term KV persisted in a Redis hash."""

    def __init__(self, client: Any, *, namespace: str = "remadk:kv") -> None:
        self._r = client
        self._ns = namespace

    def get(self, key: str) -> Optional[Any]:
        raw = self._r.hget(self._ns, key)
        return json.loads(raw) if raw is not None else None

    def set(self, key: str, value: Any) -> None:
        self._r.hset(self._ns, key, json.dumps(value, default=str))

    def items(self) -> Dict[str, Any]:
        return {k: json.loads(v) for k, v in self._r.hgetall(self._ns).items()}


class RedisEventSink:
    """EventSink that pushes events onto a Redis list (cross-process replay)."""

    def __init__(self, client: Any, *, key: str = "remadk:events") -> None:
        self._r = client
        self._key = key

    def put(self, event: Event) -> None:
        self._r.rpush(self._key, json.dumps(event.to_dict()))


class RedisStorage(LocalStorage):
    """LocalStorage with KV + event-sink swapped for Redis."""

    name = "redis"

    def __init__(self, url: str = "redis://localhost:6379/0", path: str = ".remadk") -> None:
        super().__init__(path)
        self._url = url
        self._client: Any = None

    def _conn(self) -> Any:
        if self._client is None:
            self._client = _redis_from(self._url)
        return self._client

    def kv(self) -> KVProvider:
        return RedisKV(self._conn())

    def event_sink(self) -> EventSink:
        return RedisEventSink(self._conn())
