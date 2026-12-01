"""Deterministic market anomaly detection. The LLM interprets findings; it never computes them.

Per symbol, a rolling window (default 10 minutes) of (time, price, volume) gives three signals:
- PRICE_MOVE: the largest move of the current price from the window's high (drop) or low (rise).
- VOLUME_SPIKE: mean volume of the last 3 ticks over the median volume of the rest of the window.
- VOLATILITY: realised volatility of the last 20 log returns over the baseline volatility of the rest of the window.
Signals that fire on the same tick for the same symbol are merged into one finding. A symbol is quiet for
`cooldown` seconds after a finding, unless the severity escalates, or a price move appears at the same severity as an
earlier volume or volatility finding (the move is what risk needs to know about). An ongoing condition is reported
once: after the cooldown it is reported again only if it escalates or the move worsens by WORSENING_POINTS.
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from dataclasses import dataclass, field

from app.events.schemas import SEVERITY_RANK, Severity

PRICE_THRESHOLDS = [(7.0, Severity.CRITICAL), (4.0, Severity.HIGH), (2.5, Severity.MEDIUM)]
VOLUME_THRESHOLDS = [(7.0, Severity.HIGH), (4.0, Severity.MEDIUM)]
VOL_THRESHOLDS = [(5.0, Severity.HIGH), (3.0, Severity.MEDIUM)]
MIN_SAMPLES = 30
RECENT_RETURNS = 20
WORSENING_POINTS = 1.5        # percentage points a reported move must worsen by to be reported again
PRIORITY = {"PRICE_MOVE": 3, "VOLATILITY": 2, "VOLUME_SPIKE": 1}


def pct_change(new: float, old: float) -> float:
    if old <= 0:
        raise ValueError("reference price must be positive")
    return (new - old) / old * 100.0


def log_returns(prices: list[float]) -> list[float]:
    return [math.log(b / a) for a, b in zip(prices, prices[1:]) if a > 0 and b > 0]


def realized_volatility(prices: list[float]) -> float:
    """Sample standard deviation of log returns (per tick, not annualised)."""
    r = log_returns(prices)
    return statistics.stdev(r) if len(r) >= 2 else 0.0


def grade(value: float, thresholds: list[tuple[float, Severity]]) -> Severity | None:
    for limit, sev in thresholds:
        if value >= limit:
            return sev
    return None


@dataclass
class Finding:
    symbol: str
    anomaly_type: str
    severity: Severity
    price: float
    price_change_percent: float
    reference_price: float
    volume_ratio: float | None
    volatility_ratio: float | None
    window_seconds: int
    signals: list[str] = field(default_factory=list)

    @property
    def description(self) -> str:
        direction = "downward" if self.price_change_percent < 0 else "upward"
        parts = []
        if "PRICE_MOVE" in self.signals:
            parts.append(f"Unusual {direction} price movement of {self.price_change_percent:+.2f}% within "
                         f"{self.window_seconds // 60} minutes (from {self.reference_price:.2f} to {self.price:.2f})")
        if "VOLUME_SPIKE" in self.signals and self.volume_ratio:
            parts.append(f"trading volume {self.volume_ratio:.1f}x the recent median")
        if "VOLATILITY" in self.signals and self.volatility_ratio:
            parts.append(f"realised volatility {self.volatility_ratio:.1f}x baseline")
        return "; ".join(parts) or f"{self.anomaly_type} on {self.symbol}"


@dataclass
class _Series:
    points: deque[tuple[float, float, int]] = field(default_factory=deque)
    last_alert_at: float = -1e18
    last_severity: Severity | None = None
    last_type: str | None = None
    last_change: float = 0.0


class AnomalyDetector:
    def __init__(self, window_seconds: int = 600, cooldown_seconds: int = 120) -> None:
        self.window, self.cooldown = window_seconds, cooldown_seconds
        self.series: dict[str, _Series] = {}

    def add(self, symbol: str, ts: float, price: float, volume: int) -> None:
        s = self.series.setdefault(symbol, _Series())
        s.points.append((ts, price, volume))
        while s.points and s.points[0][0] < ts - self.window:
            s.points.popleft()

    def observe(self, symbol: str, ts: float, price: float, volume: int) -> Finding | None:
        self.add(symbol, ts, price, volume)
        finding = self.evaluate(symbol)
        s = self.series[symbol]
        if finding is None:  # the condition is over: the next one is a new event (still subject to the cooldown)
            s.last_severity, s.last_type, s.last_change = None, None, 0.0
            return None
        escalated = s.last_severity is not None and (
            SEVERITY_RANK[finding.severity] > SEVERITY_RANK[s.last_severity]
            or (SEVERITY_RANK[finding.severity] == SEVERITY_RANK[s.last_severity]
                and PRIORITY[finding.anomaly_type] > PRIORITY.get(s.last_type or "", 0)))
        # an ongoing condition is reported once; again only if it escalates or the move worsens materially
        worse = abs(finding.price_change_percent) >= abs(s.last_change) + WORSENING_POINTS
        if not escalated and (ts - s.last_alert_at < self.cooldown or (s.last_severity is not None and not worse)):
            return None
        s.last_alert_at, s.last_severity, s.last_type = ts, finding.severity, finding.anomaly_type
        s.last_change = finding.price_change_percent
        return finding

    def remember(self, symbol: str, ts: float, severity: Severity, anomaly_type: str, change: float = 0.0) -> None:
        """Restore cooldown state after a restart, so stored ticks are not re-reported as a new anomaly."""
        s = self.series.setdefault(symbol, _Series())
        if ts >= s.last_alert_at:
            s.last_alert_at, s.last_severity, s.last_type, s.last_change = ts, severity, anomaly_type, change

    def evaluate(self, symbol: str) -> Finding | None:
        s = self.series.get(symbol)
        if s is None or len(s.points) < MIN_SAMPLES:
            return None
        prices = [p for _, p, _ in s.points]
        volumes = [v for _, _, v in s.points]
        price = prices[-1]
        high, low = max(prices), min(prices)
        drop, rise = pct_change(price, high), pct_change(price, low)
        change, ref = (drop, high) if abs(drop) >= abs(rise) else (rise, low)
        signals: dict[str, Severity] = {}
        if sev := grade(abs(change), PRICE_THRESHOLDS):
            signals["PRICE_MOVE"] = sev
        base_vol = statistics.median(volumes[:-3]) if len(volumes) > 3 else 0
        volume_ratio = (sum(volumes[-3:]) / 3) / base_vol if base_vol > 0 else None
        if volume_ratio and (sev := grade(volume_ratio, VOLUME_THRESHOLDS)):
            signals["VOLUME_SPIKE"] = sev
        volatility_ratio = None
        if len(prices) >= 4 * RECENT_RETURNS:
            baseline = realized_volatility(prices[:-RECENT_RETURNS])
            recent = realized_volatility(prices[-RECENT_RETURNS - 1:])
            volatility_ratio = recent / baseline if baseline > 0 else None
            if volatility_ratio and (sev := grade(volatility_ratio, VOL_THRESHOLDS)):
                signals["VOLATILITY"] = sev
        if not signals:
            return None
        primary = max(signals, key=lambda k: PRIORITY[k])
        severity = max(signals.values(), key=lambda v: SEVERITY_RANK[v])
        return Finding(symbol=symbol, anomaly_type=primary, severity=severity, price=price,
                       price_change_percent=round(change, 3), reference_price=ref,
                       volume_ratio=round(volume_ratio, 2) if volume_ratio else None,
                       volatility_ratio=round(volatility_ratio, 2) if volatility_ratio else None,
                       window_seconds=self.window, signals=sorted(signals, key=lambda k: -PRIORITY[k]))

    def stats(self, symbol: str) -> dict[str, float | int | None]:
        s = self.series.get(symbol)
        if not s or not s.points:
            return {"samples": 0}
        prices = [p for _, p, _ in s.points]
        return {"samples": len(prices), "high": max(prices), "low": min(prices), "last": prices[-1],
                "change_from_first_percent": round(pct_change(prices[-1], prices[0]), 3),
                "realized_volatility_per_tick": round(realized_volatility(prices), 6)}
