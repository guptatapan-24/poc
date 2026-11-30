"""A seedable price and volume model with injectable scenarios. Pure Python, no I/O, so it is unit-testable and
reproducible: the same seed and the same scenario requests give the same ticks. All data is SIMULATED.

Per tick, log-return = mean-reversion pull to the session anchor + scenario drift + sigma * vol_mult * N(0, 1).
"""

from __future__ import annotations

import math
import random
import uuid
from dataclasses import dataclass, field

BASE_SIGMA = 0.0006          # per-tick volatility in normal conditions
ANCHOR_PULL = 0.002          # keeps a symbol from wandering far in normal conditions


@dataclass
class Effect:
    kind: str
    remaining: int
    drift: float = 0.0          # log-return added per tick
    vol_mult: float = 1.0
    volume_mult: float = 1.0
    correlation_id: str = ""


@dataclass
class SymbolState:
    symbol: str
    price: float
    prev_close: float
    base_volume: int
    anchor: float
    day_high: float
    day_low: float
    cum_volume: int = 0
    pre_shock_price: float | None = None
    effects: list[Effect] = field(default_factory=list)

    @property
    def scenario(self) -> str:
        return self.effects[-1].kind if self.effects else "normal"


@dataclass
class Tick:
    symbol: str
    price: float
    volume: int
    bid: float
    ask: float
    prev_close: float
    scenario: str
    correlation_id: str | None


class MarketModel:
    def __init__(self, reference: dict[str, tuple[float, int]], seed: int | None = None) -> None:
        self.rng = random.Random(seed)
        self.symbols = {s: SymbolState(symbol=s, price=p, prev_close=p, base_volume=v, anchor=p, day_high=p, day_low=p)
                        for s, (p, v) in reference.items()}

    # ---- scenarios -----------------------------------------------------------------------------------------------
    def apply(self, scenario: str, symbol: str | None = None, magnitude: float | None = None,
              duration: int | None = None, correlation_id: str | None = None) -> str:
        """Schedule a scenario. Returns its correlation id (stamped on the ticks it shapes)."""
        corr = correlation_id or f"scn-{scenario}-{uuid.uuid4().hex[:10]}"
        targets = [symbol] if symbol else list(self.symbols)
        for sym in targets:
            if sym not in self.symbols:
                raise ValueError(f"unknown symbol {sym}")
        if scenario == "normal":
            for st in self.symbols.values():
                st.effects.clear()
                st.anchor = st.price
            return corr
        for sym in targets:
            st = self.symbols[sym]
            if scenario == "crash":
                m, n = magnitude or 5.5, duration or 8
                st.pre_shock_price = st.price
                st.effects.append(Effect("crash", n, drift=math.log(1 - m / 100) / n, vol_mult=2.0, volume_mult=5.0,
                                         correlation_id=corr))
            elif scenario == "recovery":
                n = duration or 20
                target = st.pre_shock_price or st.anchor
                st.effects.append(Effect("recovery", n, drift=math.log(target / st.price) / n, vol_mult=1.5,
                                         volume_mult=2.5, correlation_id=corr))
            elif scenario == "volume_spike":
                st.effects.append(Effect("volume_spike", duration or 15, vol_mult=1.5, volume_mult=magnitude or 8.0,
                                         correlation_id=corr))
            elif scenario == "high_volatility":
                st.effects.append(Effect("high_volatility", duration or 40, vol_mult=magnitude or 6.0, volume_mult=2.0,
                                         correlation_id=corr))
            elif scenario == "downtrend":
                m, n = magnitude or 4.0, duration or 90
                st.pre_shock_price = st.price
                st.effects.append(Effect("downtrend", n, drift=math.log(1 - m / 100) / n, vol_mult=1.2, volume_mult=1.5,
                                         correlation_id=corr))
            else:
                raise ValueError(f"not a market scenario: {scenario}")
        return corr

    # ---- one step ------------------------------------------------------------------------------------------------
    def step(self) -> list[Tick]:
        ticks = []
        for st in self.symbols.values():
            effect = st.effects[0] if st.effects else None
            drift = effect.drift if effect else -ANCHOR_PULL * math.log(st.price / st.anchor)
            vol = BASE_SIGMA * (effect.vol_mult if effect else 1.0)
            r = drift + vol * self.rng.gauss(0, 1)
            st.price = round(max(0.05, st.price * math.exp(r)), 2)
            st.day_high, st.day_low = max(st.day_high, st.price), min(st.day_low, st.price)
            volume = int(st.base_volume * (effect.volume_mult if effect else 1.0) * self.rng.lognormvariate(0, 0.3))
            st.cum_volume += volume
            spread = max(0.05, round(st.price * 0.0002, 2))
            ticks.append(Tick(st.symbol, st.price, volume, round(st.price - spread, 2), round(st.price + spread, 2),
                              st.prev_close, effect.kind if effect else "normal", effect.correlation_id if effect else None))
            if effect:
                effect.remaining -= 1
                if effect.remaining <= 0:
                    st.effects.pop(0)
                    if not st.effects:
                        st.anchor = st.price  # the new level becomes the reference: no snap back unless "recovery"
        return ticks
