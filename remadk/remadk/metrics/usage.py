"""Usage metrics — hot/cold analytics across runs.

Distinct from trace spans: traces answer "what happened in *this* run"; metrics
answer "what is used *across* runs". This layer counts which modules / tools /
skills / sub-agents / providers are invoked, how often, with success/fail rates,
latency and cost — so the team can categorise hot vs cold parts of RemADK.

Pure in-process rollup with no external dependency; an OTel metrics exporter can
be layered on later without changing call sites.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Dict, List, Tuple


@dataclass
class Counter:
    """Aggregate stats for one (category, name) component."""

    calls: int = 0
    failures: int = 0
    total_latency_ms: float = 0.0
    total_cost: float = 0.0
    total_tokens: int = 0

    @property
    def success_rate(self) -> float:
        return 0.0 if self.calls == 0 else (self.calls - self.failures) / self.calls

    @property
    def avg_latency_ms(self) -> float:
        return 0.0 if self.calls == 0 else self.total_latency_ms / self.calls

    def as_dict(self) -> Dict[str, float]:
        return {
            "calls": self.calls,
            "failures": self.failures,
            "success_rate": round(self.success_rate, 4),
            "avg_latency_ms": round(self.avg_latency_ms, 2),
            "total_tokens": self.total_tokens,
            "total_cost": round(self.total_cost, 6),
        }


class UsageMetrics:
    """Thread-safe component usage registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Dict[Tuple[str, str], Counter] = {}

    def record(
        self,
        category: str,
        name: str,
        *,
        ok: bool = True,
        latency_ms: float = 0.0,
        tokens: int = 0,
        cost: float = 0.0,
    ) -> None:
        key = (category, name)
        with self._lock:
            c = self._counters.setdefault(key, Counter())
            c.calls += 1
            if not ok:
                c.failures += 1
            c.total_latency_ms += latency_ms
            c.total_tokens += tokens
            c.total_cost += cost

    def snapshot(self) -> Dict[str, Dict[str, Dict[str, float]]]:
        """Nested ``{category: {name: stats}}`` rollup."""
        out: Dict[str, Dict[str, Dict[str, float]]] = {}
        with self._lock:
            for (cat, name), c in self._counters.items():
                out.setdefault(cat, {})[name] = c.as_dict()
        return out

    def hot_cold(self, *, top: int = 5) -> Dict[str, List[str]]:
        """Categorise components by call volume → ``{"hot": [...], "cold": [...]}``."""
        with self._lock:
            ranked = sorted(
                self._counters.items(), key=lambda kv: kv[1].calls, reverse=True
            )
        labels = [f"{cat}:{name}" for (cat, name), _ in ranked]
        return {"hot": labels[:top], "cold": labels[-top:][::-1]}

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()


_default = UsageMetrics()


def get_metrics() -> UsageMetrics:
    return _default
