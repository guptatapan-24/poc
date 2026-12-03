"""Holdings viability and suggested picks: deterministic scoring the Portfolio Rebalancer explains, never computes.

Every instrument in the universe gets a 0-100 score from five components (SIMULATED fundamentals plus live simulated
prices):

| Component | Weight | 0 points ... 100 points |
|---|---|---|
| Quality | 25% | ROE 5% ... 25%, averaged with debt/equity 2.0 ... 0.3 (banks: ROE only) |
| Valuation | 20% | P/E at 1.5x ... 0.7x the universe median |
| Growth | 20% | EPS growth -5% ... +25% |
| Momentum | 20% | price change over the review window -3% ... +2% |
| Risk | 15% | realised volatility 2x ... 0.5x the universe median, less 10 points per 1% below the day's high beyond 1% |

Bands are deliberately neutral (framework §8: research labels): STRONG >= 65, NEUTRAL 50-65, WEAK < 50.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import Any

WEIGHTS = {"quality": 0.25, "valuation": 0.20, "growth": 0.20, "momentum": 0.20, "risk": 0.15}
STRONG, NEUTRAL = 65.0, 50.0


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def scale(value: float, zero_at: float, full_at: float) -> float:
    """Linear 0..100 between two anchors (either direction)."""
    return round(100 * clamp01((value - zero_at) / (full_at - zero_at)), 1)


@dataclass
class InstrumentView:
    symbol: str
    name: str
    sector: str
    price: float
    pe: float | None
    roe: float | None
    debt_equity: float | None
    eps_growth: float | None
    dividend_yield: float | None
    window_return_pct: float          # simulated price change over the review window
    volatility: float                 # stdev of tick log-returns over the window
    below_high_pct: float             # % below the day's high


@dataclass
class Viability:
    symbol: str
    name: str
    sector: str
    price: float
    score: float
    band: str
    components: dict[str, float]
    notes: list[str] = field(default_factory=list)
    restricted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def band_of(score: float) -> str:
    return "STRONG" if score >= STRONG else "NEUTRAL" if score >= NEUTRAL else "WEAK"


def score_universe(universe: list[InstrumentView], restricted: set[str] | None = None) -> list[Viability]:
    restricted = restricted or set()
    pes = [u.pe for u in universe if u.pe]
    vols = [u.volatility for u in universe if u.volatility > 0]
    pe_median = statistics.median(pes) if pes else 20.0
    vol_median = statistics.median(vols) if vols else 0.0
    out = []
    for u in universe:
        notes: list[str] = []
        roe = scale(u.roe or 0, 5, 25)
        quality = roe if u.debt_equity is None else (roe + scale(u.debt_equity, 2.0, 0.3)) / 2
        valuation = scale((u.pe or pe_median) / pe_median, 1.5, 0.7)
        growth = scale(u.eps_growth or 0, -5, 25)
        momentum = scale(u.window_return_pct, -3, 2)
        risk = scale(u.volatility / vol_median, 2.0, 0.5) if vol_median > 0 else 60.0
        if u.below_high_pct > 1:
            risk = max(0.0, risk - 10 * (u.below_high_pct - 1))
        comps = {"quality": round(quality, 1), "valuation": valuation, "growth": growth, "momentum": momentum,
                 "risk": round(risk, 1)}
        score = round(sum(comps[k] * w for k, w in WEIGHTS.items()), 1)
        if (u.eps_growth or 0) < 0:
            notes.append(f"earnings shrinking ({u.eps_growth:+.0f}% EPS growth)")
        if u.pe and u.pe > 1.5 * pe_median:
            notes.append(f"rich valuation (P/E {u.pe:.0f} vs median {pe_median:.0f})")
        if u.window_return_pct <= -2:
            notes.append(f"price down {u.window_return_pct:.1f}% over the window")
        if u.roe is not None and u.roe >= 20:
            notes.append(f"high ROE ({u.roe:.0f}%)")
        if u.symbol in restricted:
            notes.append("on the compliance restricted list")
        out.append(Viability(u.symbol, u.name, u.sector, u.price, score, band_of(score), comps, notes,
                             u.symbol in restricted))
    return sorted(out, key=lambda v: -v.score)


def suggest_picks(viability: list[Viability], held: set[str], keep_sectors: list[str], *, slots: int,
                  sector_cap_names: int = 2) -> list[dict[str, Any]]:
    """Best STRONG names not held and not restricted, at most `sector_cap_names` names per sector in the result
    (counting the holdings kept)."""
    sectors: dict[str, int] = {}
    for sec in keep_sectors:
        sectors[sec] = sectors.get(sec, 0) + 1
    picks = []
    for v in viability:
        if len(picks) >= slots:
            break
        if v.symbol in held or v.restricted or v.band != "STRONG":
            continue
        if sectors.get(v.sector, 0) >= sector_cap_names:
            continue
        sectors[v.sector] = sectors.get(v.sector, 0) + 1
        best = max(v.components, key=lambda k: v.components[k])
        picks.append({"symbol": v.symbol, "name": v.name, "sector": v.sector, "score": v.score, "band": v.band,
                      "price": v.price, "strongest_component": best, "components": v.components, "notes": v.notes})
    return picks
