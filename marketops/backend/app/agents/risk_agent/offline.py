"""Offline (no-LLM) policy for the risk agent."""

from __future__ import annotations

from typing import Any

from app.adk.offline_model import Conversation, call


def policy(conv: Conversation) -> Any:
    f = conv.facts
    if not f:
        if not conv.called("get_strategy_exposure"):
            return call("get_strategy_exposure", strategy_id="STRAT-MR-01")
        r = conv.last("get_strategy_exposure") or {}
        return (f"Status: {r.get('name')} gross exposure INR {r.get('gross_exposure'):,} "
                f"({r.get('utilization_pct')}% of limit, simulated).")
    if not conv.called("get_strategy_exposure"):
        return call("get_strategy_exposure", strategy_id=f["strategy_id"])
    symbols = f.get("symbols") or []
    if symbols and not conv.called("get_recent_anomalies"):
        return call("get_recent_anomalies", symbol=f.get("top_symbol") or symbols[0], minutes=15)
    if not conv.called("publish_risk_alert"):
        exp = conv.last("get_strategy_exposure") or {}
        anomalies = conv.last("get_recent_anomalies") or []
        top = max(f.get("affected_positions") or [{}], key=lambda p: abs(p.get("market_value", 0)))
        cause = (f"A {anomalies[0]['severity']} market anomaly on {top.get('symbol')} "
                 f"({anomalies[0].get('price_change_percent')}%) coincides with the breach. "
                 if anomalies else "No market anomaly is linked; the breach comes from trading activity. ")
        orders = exp.get("open_orders") or []
        text = (f"{f['description']}. The largest contributor is {top.get('symbol')} "
                f"(INR {top.get('market_value', 0):,.0f}, unrealised P&L INR {top.get('unrealized_pnl', 0):,.0f}). "
                f"{cause}Strategy status {exp.get('status')}, {len(orders)} working order(s). Severity {f['severity']}.")
        if f["alert_type"] in ("EXPOSURE_LIMIT_BREACH", "DRAWDOWN_BREACH") and f["severity"] in ("HIGH", "CRITICAL"):
            mitigation = "Pause the strategy to stop further accumulation, then review its open orders and positions."
        else:
            mitigation = "Monitor closely; reduce the position if utilisation keeps rising."
        return call("publish_risk_alert", alert_id=f["alert_id"], assessment=text, recommended_mitigation=mitigation)
    return f"Published {f['severity']} {f['alert_type']} for {f['strategy_id']}."
