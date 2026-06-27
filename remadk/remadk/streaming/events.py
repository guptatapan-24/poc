"""Event streaming — seq-numbered, replayable, pluggable sink.

Every run produces an ordered event stream (agent turns, tool calls, delegations,
status notes). Events carry a monotonic ``seq`` so a reconnecting client can
``replay(since_seq=N)`` and catch up exactly. Durable events are buffered for
replay; transient ones (heartbeats) are delivered to the sink but not retained.

The sink is pluggable: the in-memory default has zero deps; Redis/Channels sinks
are optional and never a hard dependency (plan §4f). The runtime wires
``ToolContext.emit`` to :meth:`EventStream.emit`, and because ``emit`` is a plain
callable reference it survives LangGraph's per-node config copying (unlike
``ctx`` *state* mutations) — so events emitted inside graph nodes reach the one
shared stream.
"""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Event:
    seq: int
    type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    run_id: str = ""
    thread_id: str = ""
    ts: str = field(default_factory=_now_iso)
    durable: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq,
            "type": self.type,
            "payload": self.payload,
            "run_id": self.run_id,
            "thread_id": self.thread_id,
            "ts": self.ts,
        }


@runtime_checkable
class EventSink(Protocol):
    """Receives every event as it is emitted (durable + transient)."""

    def put(self, event: Event) -> None: ...


class InMemorySink:
    """Default sink — collects events in a list. Zero deps."""

    def __init__(self) -> None:
        self.events: List[Event] = []

    def put(self, event: Event) -> None:
        self.events.append(event)


class EventStream:
    """Monotonic, replayable event stream for one runtime/session."""

    def __init__(self, sink: Optional[EventSink] = None) -> None:
        self._sink: EventSink = sink if sink is not None else InMemorySink()
        self._seq = itertools.count(1)
        self._buffer: List[Event] = []  # durable events, for replay
        self._lock = threading.Lock()
        self._run_id = ""
        self._thread_id = ""

    def bind(self, *, run_id: str = "", thread_id: str = "") -> None:
        """Set the run/thread stamped onto subsequently emitted events."""
        self._run_id = run_id
        self._thread_id = thread_id

    def emit(self, event: Dict[str, Any]) -> Event:
        """Emit one event. Accepts a dict (``{"type": ..., ...}``) — matches the
        ``ctx.emit(dict)`` call shape used by tools and loop nodes."""
        data = dict(event or {})
        etype = data.pop("type", "event")
        durable = bool(data.pop("durable", True))
        with self._lock:
            ev = Event(
                seq=next(self._seq),
                type=etype,
                payload=data,
                run_id=self._run_id,
                thread_id=self._thread_id,
                durable=durable,
            )
            if durable:
                self._buffer.append(ev)
        self._sink.put(ev)
        return ev

    def replay(self, since_seq: int = 0) -> List[Event]:
        """Durable events with ``seq > since_seq`` (catch-up after reconnect)."""
        with self._lock:
            return [e for e in self._buffer if e.seq > since_seq]

    @property
    def events(self) -> List[Event]:
        with self._lock:
            return list(self._buffer)

    def last_seq(self) -> int:
        with self._lock:
            return self._buffer[-1].seq if self._buffer else 0
