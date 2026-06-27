"""Cron scheduling — run a Master on a recurring schedule.

A recurring agent job is a ``(cron expression, Master, input)`` triple: when the
clock matches the expression the Master runs once (via :func:`run_master_result`,
so checkpointing/activity/streaming all apply). The cron parser is a zero-dep
standard 5-field implementation (``minute hour dom month dow``) supporting ``*``,
ranges (``a-b``), steps (``*/n``, ``a-b/n``) and lists (``a,b,c``) — no
``croniter`` dependency.

Testability: the scheduler is split into a pure ``due_jobs(at)`` /
``CronExpr.matches(at)`` core and an async ``tick(at)`` that fires due jobs once,
so the whole thing is provable offline without sleeping. ``run_forever`` is the
thin real-clock loop on top (minute granularity).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set

from ..agent.master import Master
from ..runner import run_master_result

# (field name, low, high) — standard cron, dow 0-6 with 0=Sunday (7 also Sunday).
_FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("dom", 1, 31),
    ("month", 1, 12),
    ("dow", 0, 6),
)


def _parse_field(spec: str, low: int, high: int) -> Set[int]:
    """Expand one cron field into the explicit set of values it matches."""
    out: Set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty cron field component in {spec!r}")
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError(f"cron step must be positive: {spec!r}")
        if part == "*":
            start, end = low, high
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(part)
        for v in range(start, end + 1, step):
            if v == 7 and high == 6:  # dow: 7 == Sunday == 0
                v = 0
            if not (low <= v <= high):
                raise ValueError(f"cron value {v} out of range for {spec!r}")
            out.add(v)
    return out


def _cron_dow(at: datetime) -> int:
    """datetime weekday (Mon=0..Sun=6) -> cron dow (Sun=0..Sat=6)."""
    return (at.weekday() + 1) % 7


@dataclass
class CronExpr:
    """A parsed standard 5-field cron expression (minute granularity)."""

    minute: Set[int]
    hour: Set[int]
    dom: Set[int]
    month: Set[int]
    dow: Set[int]
    raw: str = ""
    _dom_restricted: bool = False
    _dow_restricted: bool = False

    @classmethod
    def parse(cls, expr: str) -> "CronExpr":
        fields = expr.split()
        if len(fields) != 5:
            raise ValueError(
                f"cron expression must have 5 fields (got {len(fields)}): {expr!r}"
            )
        sets = {name: _parse_field(fields[i], lo, hi) for i, (name, lo, hi) in enumerate(_FIELDS)}
        return cls(
            minute=sets["minute"],
            hour=sets["hour"],
            dom=sets["dom"],
            month=sets["month"],
            dow=sets["dow"],
            raw=expr,
            _dom_restricted=fields[2] != "*",
            _dow_restricted=fields[4] != "*",
        )

    def matches(self, at: datetime) -> bool:
        if at.minute not in self.minute or at.hour not in self.hour:
            return False
        if at.month not in self.month:
            return False
        dom_ok = at.day in self.dom
        dow_ok = _cron_dow(at) in self.dow
        # Standard cron: when BOTH day-of-month and day-of-week are restricted the
        # match is the UNION (either matches); otherwise the active one must match.
        if self._dom_restricted and self._dow_restricted:
            return dom_ok or dow_ok
        return dom_ok and dow_ok


@dataclass
class CronJob:
    name: str
    expr: CronExpr
    master: Master
    user_input: str
    run_kwargs: Dict[str, Any] = field(default_factory=dict)
    last_fired: Optional[datetime] = None
    fire_count: int = 0


class CronScheduler:
    """Registers recurring Master jobs and fires them when the clock matches.

    Drive it two ways:

    - ``await tick(at)`` — evaluate all jobs against ``at`` once, run the due ones
      (deterministic, no sleeping — used in tests and event-loop integrations).
    - ``await run_forever(clock=...)`` — minute-granularity real loop that calls
      ``tick`` on each minute boundary until ``stop()``.
    """

    def __init__(self) -> None:
        self._jobs: Dict[str, CronJob] = {}
        self._running = False

    def add(
        self,
        name: str,
        cron_expr: str,
        master: Master,
        user_input: str,
        **run_kwargs: Any,
    ) -> CronJob:
        if name in self._jobs:
            raise ValueError(f"duplicate cron job name: {name!r}")
        job = CronJob(
            name=name,
            expr=CronExpr.parse(cron_expr),
            master=master,
            user_input=user_input,
            run_kwargs=run_kwargs,
        )
        self._jobs[name] = job
        return job

    def remove(self, name: str) -> None:
        self._jobs.pop(name, None)

    @property
    def jobs(self) -> List[CronJob]:
        return list(self._jobs.values())

    def due_jobs(self, at: datetime) -> List[CronJob]:
        """Jobs whose expression matches ``at`` and that didn't already fire for it."""
        minute = at.replace(second=0, microsecond=0)
        return [
            j
            for j in self._jobs.values()
            if j.expr.matches(minute) and j.last_fired != minute
        ]

    async def tick(self, at: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Fire every job due at ``at`` (default: now, UTC) exactly once. Returns
        the per-job result dicts. A job is not re-fired within the same minute."""
        at = (at or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
        results: List[Dict[str, Any]] = []
        for job in self.due_jobs(at):
            job.last_fired = at
            job.fire_count += 1
            result = await run_master_result(
                job.master, job.user_input, **job.run_kwargs
            )
            results.append({"job": job.name, "fired_at": at.isoformat(), "result": result})
        return results

    async def run_forever(
        self,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        poll_seconds: float = 60.0,
    ) -> None:
        """Real-clock loop: tick once per minute boundary until :meth:`stop`."""
        self._running = True
        while self._running:
            await self.tick(clock())
            # Sleep to the next minute boundary (bounded by poll_seconds).
            now = clock()
            nxt = (now + timedelta(minutes=1)).replace(second=0, microsecond=0)
            delay = max(0.0, min(poll_seconds, (nxt - now).total_seconds()))
            await asyncio.sleep(delay)

    def stop(self) -> None:
        self._running = False
