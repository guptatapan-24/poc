"""Compliance rules (Finflock Agentic Framework v1.1, section 6.5, Compliance Agent, figure 9 and its rule table).

Pure and deterministic: the Compliance Agent's LLM drafts the decision note; it never decides whether a rule passed.

Three checkpoints:
- PRE_ACTIVATION, before a strategy is activated or edited: suitability, mode and registration, parameter bands.
- PRE_RELEASE, before each order intent reaches the venue: pre-trade risk on, kill switches clear, restricted list,
  position limits, order-rate and order-type policy.
- POST_EXECUTION, after a fill: surveillance (limit respected, slippage).

Severity: HARD failures cannot be overridden (rejected at once); SOFT failures HOLD the subject for the compliance
officer, who may override with a recorded reason or reject.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class RuleResult:
    rule: str
    passed: bool
    severity: str      # HARD or SOFT (FLAG for post-execution findings)
    detail: str
    basis: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def outcome(results: list[RuleResult]) -> str:
    """PASSED, HELD (a soft rule failed: sign-off needed) or REJECTED (a hard rule failed)."""
    if any(not r.passed and r.severity == "HARD" for r in results):
        return "REJECTED"
    if any(not r.passed for r in results):
        return "HELD"
    return "PASSED"


def failed(results: list[RuleResult]) -> list[str]:
    return [r.rule for r in results if not r.passed]


# ---- before activation -------------------------------------------------------------------------------------------
def check_activation(*, strategy_id: str, kind: str, capital: float, max_exposure: float, max_drawdown_pct: float,
                     max_concentration_pct: float, mode: str, profile: str, settings: dict[str, Any]) -> list[RuleResult]:
    bands = settings["profile_bands"].get(profile) or settings["profile_bands"]["Moderate"]
    out = [RuleResult("SUITABILITY", kind in bands["families"], "SOFT",
                      f"Strategy family '{kind}' {'is' if kind in bands['families'] else 'is not'} suitable for a "
                      f"{profile} client profile (allowed: {', '.join(bands['families'])})",
                      "Risk Profile (Screen Plan §5.3); planned risk profiles (engine Ch. 19)")]
    if mode == "LIVE":
        out.append(RuleResult("LIVE_GATE", bool(settings.get("live_trading_allowed")), "HARD",
                              "LIVE requested; the live trading gate is "
                              + ("on" if settings.get("live_trading_allowed") else "OFF"),
                              "Engine §8.6"))
        registered = strategy_id in (settings.get("registered_algos") or [])
        out.append(RuleResult("ALGO_REGISTRATION", registered, "HARD",
                              f"{strategy_id} is {'' if registered else 'not '}registered as an algo through the broker",
                              "SEBI retail algo framework (circular of 4 Feb 2025)"))
    else:
        out.append(RuleResult("MODE", mode == "PAPER", "HARD", f"Mode {mode}", "Engine §8.6"))
    exposure_pct = max_exposure / capital * 100 if capital else 0.0
    out.append(RuleResult("PARAM_EXPOSURE_BAND", exposure_pct <= bands["max_exposure_pct_capital"], "SOFT",
                          f"Exposure limit is {exposure_pct:.0f}% of capital (band ≤ {bands['max_exposure_pct_capital']}% "
                          f"for {profile})", "Engine §19.2 validation"))
    out.append(RuleResult("PARAM_DRAWDOWN_BAND", max_drawdown_pct <= bands["max_drawdown_pct"], "SOFT",
                          f"Drawdown limit {max_drawdown_pct:.2f}% (band ≤ {bands['max_drawdown_pct']}%)",
                          "Engine §19.2 validation"))
    out.append(RuleResult("PARAM_CONCENTRATION_BAND", max_concentration_pct <= bands["max_concentration_pct"], "SOFT",
                          f"Concentration limit {max_concentration_pct:.0f}% (band ≤ {bands['max_concentration_pct']}%)",
                          "Engine §19.2 validation"))
    return out


# ---- before each order intent is released ------------------------------------------------------------------------
def check_order(*, symbol: str, side: str, quantity: int, price: float, order_type: str, strategy_status: str,
                position_qty: int, position_limit_value: float, restricted_reason: str | None,
                orders_last_minute: int, kill_switch_engaged: bool, settings: dict[str, Any]) -> list[RuleResult]:
    out = [
        RuleResult("PRETRADE_RISK_ENABLED", bool(settings.get("pretrade_risk_enabled")), "HARD",
                   "Pre-trade risk checks are " + ("on" if settings.get("pretrade_risk_enabled") else "SWITCHED OFF"),
                   "Engine §7.12.2 (a bypass skips hedge and collateral checks)"),
        RuleResult("KILL_SWITCH_CLEAR", not kill_switch_engaged and strategy_status != "HALTED", "HARD",
                   "Kill switches clear" if not kill_switch_engaged and strategy_status != "HALTED"
                   else "A kill switch is engaged (emergency stop / strategy halted)", "Engine §7.12; framework §6.4"),
        RuleResult("RESTRICTED_LIST", restricted_reason is None, "SOFT",
                   f"{symbol} is on the restricted list: {restricted_reason}" if restricted_reason
                   else f"{symbol} is not restricted", "Firm restricted list; engine §15.1 item 9"),
    ]
    resulting = position_qty + quantity if side == "BUY" else position_qty - quantity
    value = resulting * price
    out.append(RuleResult("POSITION_LIMIT", side == "SELL" or value <= position_limit_value, "SOFT",
                          f"Resulting {symbol} position ₹{value:,.0f} vs limit ₹{position_limit_value:,.0f}",
                          "Exchange / firm position limits"))
    limit = int(settings.get("max_orders_per_minute") or 0)
    out.append(RuleResult("ORDER_RATE", limit <= 0 or orders_last_minute <= limit, "SOFT",
                          f"{orders_last_minute} orders from this strategy in the last minute (limit {limit})",
                          "Order-rate policy (OPS); SEBI retail algo framework"))
    market_ok = order_type != "MKT" or bool(settings.get("allow_market_orders"))
    out.append(RuleResult("ORDER_TYPE", market_ok, "SOFT",
                          f"{order_type} order" + ("" if market_ok else ": market orders are not allowed, use a limit"),
                          "Engine §15.1 item 9 (limit rather than market orders)"))
    return out


# ---- after execution ---------------------------------------------------------------------------------------------
def check_execution(*, side: str, fill_price: float, limit_price: float, settings: dict[str, Any]) -> list[RuleResult]:
    beyond = fill_price > limit_price if side == "BUY" else fill_price < limit_price
    slippage_bps = (fill_price - limit_price) / limit_price * 1e4 * (1 if side == "BUY" else -1)
    threshold = float(settings.get("surveillance_slippage_bps") or 50)
    return [
        RuleResult("LIMIT_RESPECTED", not beyond, "FLAG",
                   f"{side} filled at {fill_price:.2f} vs limit {limit_price:.2f}", "Engine §8.8.3, §8.9"),
        RuleResult("SLIPPAGE", slippage_bps <= threshold, "FLAG",
                   f"Adverse slippage {max(0.0, slippage_bps):.1f} bps vs limit (threshold {threshold:.0f} bps)",
                   "Engine §8.9; paper run issue 8"),
    ]
