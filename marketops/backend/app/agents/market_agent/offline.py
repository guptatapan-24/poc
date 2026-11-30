"""Offline (no-LLM) policy for the market agent: rule-based interpretation of the detector's facts."""

from __future__ import annotations

from typing import Any

from app.adk.offline_model import Conversation, call


def drivers(f: dict[str, Any]) -> list[str]:
    change = f.get("price_change_percent") or 0
    signals = f.get("signals", [])
    out = []
    if change < 0 and "VOLUME_SPIKE" in signals:
        out += ["Aggressive selling / liquidation pressure on heavy volume", "Possible negative news or a block sale"]
    elif change < 0:
        out += ["Price gap on thin liquidity", "Stop-loss cascade"]
    elif change > 0:
        out += ["Short covering or momentum buying", "Possible positive news flow"]
    if "VOLATILITY" in signals:
        out.append("Volatility regime shift")
    if not out and "VOLUME_SPIKE" in signals:
        out.append("Unusual participation without a price move (accumulation or a large crossing)")
    return out


def policy(conv: Conversation) -> Any:
    f = conv.facts
    if not f:
        if not conv.called("get_market_snapshot"):
            return call("get_market_snapshot", symbol="RELIANCE")
        snap = conv.last("get_market_snapshot") or {}
        return f"Status: RELIANCE at {snap.get('last_price')} ({snap.get('day_change_percent')}% on the day, simulated)."
    if not conv.called("get_price_history"):
        return call("get_price_history", symbol=f["symbol"], minutes=10)
    if not conv.called("publish_market_anomaly"):
        hist = conv.last("get_price_history") or {}
        change = f.get("price_change_percent") or 0
        direction = "fell" if change < 0 else "rose"
        text = (f"{f['symbol']} {direction} {abs(change):.2f}% from {f.get('reference_price')} to {f.get('price')} "
                f"inside the {f.get('window_seconds', 600) // 60}-minute window ({hist.get('samples', 0)} ticks seen). "
                f"Severity {f['severity']}: {f['description']}. Watch for follow-through and for strategies "
                f"holding {f['symbol']} adding exposure into the move.")
        confidence = "high" if f["severity"] in ("HIGH", "CRITICAL") else "medium"
        return call("publish_market_anomaly", anomaly_id=f["anomaly_id"], interpretation=text, likely_drivers=drivers(f),
                    confidence=confidence)
    return f"Published the {f['severity']} {f['anomaly_type']} anomaly for {f['symbol']}."
