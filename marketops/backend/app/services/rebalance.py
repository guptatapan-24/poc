"""Rebalance preview: the "engine" side of the Rebalancing Agent (Finflock framework §6.5). Deterministic. The agent never
invents trades; it explains this preview.

Targets: holdings in the WEAK band (or restricted) are exited; kept holdings plus suggested picks fill up to MAX_NAMES;
weights are proportional to viability score, capped per name, and invested up to (1 - cash buffer) of NAV and the
strategy's exposure limit.

Trades, with the engine rules the framework lists (every suppressed trade carries its reason):
- DRIFT_BELOW_BAND: |current - target weight| below 1% of NAV
- NOTIONAL_BELOW_MINIMUM: notional below ₹10
- COST_ABOVE_BENEFIT: estimated cost (0.12% + ₹20) above benefit (5% of the drift being corrected, a tracking proxy)
- COMPLIANCE_RESTRICTED: a buy of a restricted security (sells are allowed)
- TURNOVER_CAP: one-sided turnover (the larger of total sells and total buys) above 25% of NAV: sells are kept in
  priority order (exits first), buys are scaled or suppressed
- CASH_BUFFER: buys never take cash below 2% of NAV
Order of execution: SELLS, then BUYS once the sells reach a 0.95 fill ratio (in the OMS).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from app.services.viability import Viability, suggest_picks

RULES = {"drift_band": 0.01, "min_notional": 10.0, "turnover_cap": 0.25, "cash_buffer": 0.02, "single_name_cap": 0.20,
         "max_names": 8, "cost_rate": 0.0012, "cost_fixed": 20.0, "benefit_rate": 0.05, "fill_ratio": 0.95}


@dataclass
class HoldingView:
    symbol: str
    quantity: int
    price: float
    avg_price: float

    @property
    def value(self) -> float:
        return self.quantity * self.price


def build_targets(viability: list[Viability], holdings: list[HoldingView]) -> tuple[list[dict], list[dict], list[dict]]:
    """(targets [{symbol, weight, score, reason}], exits [{symbol, reason}], picks)."""
    by = {v.symbol: v for v in viability}
    held = [h for h in holdings if h.quantity > 0 and h.symbol in by]
    keep = [h for h in held if by[h.symbol].band != "WEAK" and not by[h.symbol].restricted]
    exits = [{"symbol": h.symbol, "band": by[h.symbol].band, "score": by[h.symbol].score,
              "reason": "restricted security" if by[h.symbol].restricted else
              f"WEAK viability ({by[h.symbol].score:.0f}): " + ("; ".join(by[h.symbol].notes) or "low composite score")}
             for h in held if h not in keep]
    slots = max(0, RULES["max_names"] - len(keep))
    picks = suggest_picks(viability, {h.symbol for h in held}, [by[h.symbol].sector for h in keep], slots=slots)
    names = [(h.symbol, by[h.symbol].score, "kept holding") for h in keep] + \
            [(p["symbol"], p["score"], "suggested pick") for p in picks]
    if not names:
        return [], exits, picks
    weights = cap_weights({sym: score for sym, score, _ in names}, RULES["single_name_cap"])
    targets = [{"symbol": sym, "weight": round(weights[sym], 4), "score": score, "reason": why}
               for sym, score, why in names]
    return sorted(targets, key=lambda t: -t["weight"]), exits, picks


def cap_weights(scores: dict[str, float], cap: float) -> dict[str, float]:
    """Weights proportional to score, no weight above `cap` (excess redistributed), summing to 1."""
    weights = {k: v / sum(scores.values()) for k, v in scores.items()}
    if cap * len(weights) < 1:
        cap = 1 / len(weights)
    for _ in range(20):
        over = {k: w for k, w in weights.items() if w > cap + 1e-9}
        if not over:
            break
        excess = sum(w - cap for w in over.values())
        free = {k: w for k, w in weights.items() if k not in over}
        for k in over:
            weights[k] = cap
        total_free = sum(free.values())
        for k, w in free.items():
            weights[k] = w + excess * (w / total_free if total_free else 1 / len(free))
    return weights


def plan_trades(*, nav: float, cash: float, max_exposure: float, holdings: list[HoldingView], targets: list[dict],
                prices: dict[str, float], restricted: set[str]) -> tuple[list[dict], list[dict], dict[str, Any]]:
    """(trades, suppressed, metrics). Trades are {symbol, side, quantity, price, notional, drift, reason}."""
    invest = min(nav * (1 - RULES["cash_buffer"]), max_exposure * (1 - RULES["cash_buffer"]))
    tgt_w = {t["symbol"]: t["weight"] for t in targets}
    cur = {h.symbol: h for h in holdings if h.quantity > 0}
    symbols = sorted(set(tgt_w) | set(cur))
    candidates, suppressed = [], []
    for sym in symbols:
        price = prices.get(sym) or (cur[sym].price if sym in cur else 0.0)
        if price <= 0:
            continue
        cur_val = cur[sym].value if sym in cur else 0.0
        tgt_val = tgt_w.get(sym, 0.0) * invest
        diff = tgt_val - cur_val
        drift = (cur_val - tgt_val) / nav if nav else 0.0
        side = "BUY" if diff > 0 else "SELL"
        exiting = sym in cur and sym not in tgt_w
        qty = cur[sym].quantity if exiting else int(math.floor(abs(diff) / price))
        notional = round(qty * price, 2)
        base = {"symbol": sym, "side": side, "quantity": qty, "price": round(price, 2), "notional": notional,
                "drift": round(drift, 4), "current_value": round(cur_val, 2), "target_value": round(tgt_val, 2),
                "target_weight": tgt_w.get(sym, 0.0)}
        cost = RULES["cost_rate"] * notional + RULES["cost_fixed"]
        benefit = abs(drift) * nav * RULES["benefit_rate"]
        if not exiting and abs(drift) < RULES["drift_band"]:
            suppressed.append({**base, "reason": "DRIFT_BELOW_BAND",
                               "detail": f"drift {abs(drift) * 100:.2f}% < {RULES['drift_band'] * 100:.0f}% band"})
        elif notional < RULES["min_notional"] or qty <= 0:
            suppressed.append({**base, "reason": "NOTIONAL_BELOW_MINIMUM", "detail": f"₹{notional:,.0f} < ₹10"})
        elif not exiting and cost > benefit:
            suppressed.append({**base, "reason": "COST_ABOVE_BENEFIT",
                               "detail": f"cost ₹{cost:,.0f} > benefit ₹{benefit:,.0f}"})
        elif side == "BUY" and sym in restricted:
            suppressed.append({**base, "reason": "COMPLIANCE_RESTRICTED", "detail": f"{sym} is restricted"})
        else:
            base["reason"] = "exit: WEAK or restricted" if exiting else ("trim overweight" if side == "SELL"
                                                                          else "add to target" if sym in cur else
                                                                          "new position (suggested pick)")
            candidates.append(base)

    cap = RULES["turnover_cap"] * nav  # one-sided: applies to sells and to buys separately
    trades: list[dict] = []
    used = 0.0  # sells
    sells = sorted([c for c in candidates if c["side"] == "SELL"],
                   key=lambda c: (c["reason"] != "exit: WEAK or restricted", -abs(c["drift"])))
    for c in sells:
        if used + c["notional"] <= cap:
            trades.append(c)
            used += c["notional"]
        else:
            suppressed.append({**c, "reason": "TURNOVER_CAP", "detail": "would exceed the 25% turnover cap"})
    proceeds = sum(t["notional"] for t in trades)
    cash_room = cash + proceeds - RULES["cash_buffer"] * nav
    budget = min(cash_room, cap)
    limiter = "CASH_BUFFER" if cash_room <= cap else "TURNOVER_CAP"
    bought = 0.0
    for c in sorted([c for c in candidates if c["side"] == "BUY"], key=lambda c: c["drift"]):  # most underweight first
        if budget < RULES["min_notional"]:
            suppressed.append({**c, "reason": limiter, "detail": "no budget left within the "
                               + ("2% cash buffer" if limiter == "CASH_BUFFER" else "25% turnover cap")})
            continue
        if c["notional"] > budget:
            qty = int(budget // c["price"])
            if qty <= 0:
                suppressed.append({**c, "reason": "TURNOVER_CAP", "detail": "scaled to zero"})
                continue
            c = {**c, "quantity": qty, "notional": round(qty * c["price"], 2),
                 "reason": c["reason"] + (" (scaled to the cash buffer)" if limiter == "CASH_BUFFER"
                                          else " (scaled to the turnover cap)")}
        trades.append(c)
        budget -= c["notional"]
        bought += c["notional"]
    used = max(used, bought)

    invested_before = sum(h.value for h in cur.values())
    after = {h.symbol: h.value for h in cur.values()}
    for t in trades:
        after[t["symbol"]] = after.get(t["symbol"], 0.0) + (t["notional"] if t["side"] == "BUY" else -t["notional"])
    cash_after = cash + sum(t["notional"] for t in trades if t["side"] == "SELL") - \
        sum(t["notional"] for t in trades if t["side"] == "BUY")
    est_cost = sum(RULES["cost_rate"] * t["notional"] + RULES["cost_fixed"] for t in trades)
    metrics = {"nav": round(nav, 2), "cash_before": round(cash, 2), "cash_after_est": round(cash_after, 2),
               "cash_buffer": round(RULES["cash_buffer"] * nav, 2), "invested_before": round(invested_before, 2),
               "invested_after_est": round(sum(v for v in after.values() if v > 0), 2),
               "turnover": round(used, 2), "turnover_pct": round(used / nav * 100, 2) if nav else 0.0,
               "turnover_cap_pct": RULES["turnover_cap"] * 100, "n_sells": sum(t["side"] == "SELL" for t in trades),
               "n_buys": sum(t["side"] == "BUY" for t in trades), "est_cost": round(est_cost, 2),
               "weights_before": {k: round(v / nav, 4) for k, v in sorted(((h.symbol, h.value) for h in cur.values()))},
               "weights_after_est": {k: round(v / nav, 4) for k, v in sorted(after.items()) if v > 0},
               "rules": RULES}
    trades.sort(key=lambda t: t["side"] != "SELL")  # sells first
    return trades, suppressed, metrics
