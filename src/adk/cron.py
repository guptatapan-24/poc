"""Dependency-free standard 5-field cron (minute hour dom month dow), UTC, minute granularity."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("dom", 1, 31), ("month", 1, 12), ("dow", 0, 6))


def _parse_field(spec: str, low: int, high: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty cron field component in {spec!r}")
        step = 1
        stepped = "/" in part
        if stepped:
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
            start = int(part)
            end = high if stepped else start  # 5/15 means 5-max/15
        for v in range(start, end + 1, step):
            if v == 7 and high == 6:  # dow: 7 is Sunday too
                v = 0
            if not low <= v <= high:
                raise ValueError(f"cron value {v} out of range for {spec!r}")
            out.add(v)
    return out


@dataclass(frozen=True)
class Cron:
    minute: frozenset[int]
    hour: frozenset[int]
    dom: frozenset[int]
    month: frozenset[int]
    dow: frozenset[int]
    dom_restricted: bool
    dow_restricted: bool

    @classmethod
    def parse(cls, expr: str) -> Cron:
        fields = expr.split()
        if len(fields) != 5:
            raise ValueError(f"cron expression must have 5 fields, got {len(fields)}: {expr!r}")
        sets = {name: frozenset(_parse_field(fields[i], lo, hi)) for i, (name, lo, hi) in enumerate(_FIELDS)}
        return cls(**sets, dom_restricted=fields[2] != "*", dow_restricted=fields[4] != "*")

    def matches(self, at: datetime) -> bool:
        if at.minute not in self.minute or at.hour not in self.hour or at.month not in self.month:
            return False
        dom_ok = at.day in self.dom
        dow_ok = (at.weekday() + 1) % 7 in self.dow  # python Mon=0, cron Sun=0
        # standard cron: when both day fields are restricted, either one matches
        return (dom_ok or dow_ok) if self.dom_restricted and self.dow_restricted else (dom_ok and dow_ok)

    def next_after(self, at: datetime) -> datetime:
        """The first matching minute strictly after `at`."""
        t = at.replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(366 * 24 * 60 * 5):  # five years covers every satisfiable date, Feb 29 included
            if self.matches(t):
                return t
            t += timedelta(minutes=1)
        raise ValueError("cron expression never fires")
