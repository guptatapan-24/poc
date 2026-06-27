"""Activity records — durable log of every run + state continuity.

A record per agent run/interaction (who, goal, status, timing, steps, outcome).
This is the "keep all activity records" requirement — an audit + continuity log,
NOT a messaging channel. Combined with the event stream's ``replay(since_seq)``,
a client that drops and reconnects can restore both *what happened* (records) and
*the live event tail* (stream) without losing state.
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ActivityRecord:
    run_id: str
    agent: str
    thread_id: str = ""
    goal: str = ""
    status: str = "running"  # running | completed | failed
    steps: int = 0
    outcome: str = ""
    started_at: str = field(default_factory=_now_iso)
    ended_at: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ActivityLog:
    """Thread-safe in-memory activity log (swappable for a durable backend)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: Dict[str, ActivityRecord] = {}

    def start(self, *, run_id: str, agent: str, thread_id: str = "", goal: str = "") -> ActivityRecord:
        rec = ActivityRecord(run_id=run_id, agent=agent, thread_id=thread_id, goal=goal)
        with self._lock:
            self._records[run_id] = rec
        return rec

    def finish(
        self, run_id: str, *, status: str = "completed", steps: int = 0, outcome: str = ""
    ) -> Optional[ActivityRecord]:
        with self._lock:
            rec = self._records.get(run_id)
            if rec is None:
                return None
            rec.status = status
            rec.steps = steps
            rec.outcome = outcome
            rec.ended_at = _now_iso()
            return rec

    def get(self, run_id: str) -> Optional[ActivityRecord]:
        with self._lock:
            return self._records.get(run_id)

    def by_thread(self, thread_id: str) -> List[ActivityRecord]:
        with self._lock:
            return [r for r in self._records.values() if r.thread_id == thread_id]

    def all(self) -> List[ActivityRecord]:
        with self._lock:
            return list(self._records.values())

    def __len__(self) -> int:
        return len(self._records)


_default = ActivityLog()


def get_activity_log() -> ActivityLog:
    return _default
