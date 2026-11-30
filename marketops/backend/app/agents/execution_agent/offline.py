"""Offline (no-LLM) policy for the execution agent."""

from __future__ import annotations

from typing import Any

from app.adk.offline_model import Conversation, call


def policy(conv: Conversation) -> Any:
    f = conv.facts
    if not f:
        if not conv.called("get_execution_stats"):
            return call("get_execution_stats", minutes=5)
        st = conv.last("get_execution_stats") or {}
        return (f"Status: {st.get('working_orders')} working orders, rejection rate {st.get('rejection_rate_percent')}% "
                "over 5 minutes (simulated).")
    if f.get("order_id") and not conv.called("get_order_details"):
        return call("get_order_details", order_id=f["order_id"])
    if not conv.called("get_execution_stats"):
        return call("get_execution_stats", minutes=5)
    if not conv.called("publish_execution_alert"):
        st = conv.last("get_execution_stats") or {}
        venue = st.get("rejection_rate_percent", 0) > 20 or "GATEWAY_TIMEOUT" in (st.get("reject_reasons") or {})
        cause = ("The venue looks degraded: rejections and stalled orders are not limited to this order."
                 if venue else "Other orders are completing normally, so this looks specific to the order or its symbol.")
        text = (f"{f['description']}. Over the last 5 minutes: {st.get('working_orders')} working orders, rejection rate "
                f"{st.get('rejection_rate_percent')}%, {st.get('fills')} fills. {cause} Operators should check the "
                "gateway session and the order's limit price against the market.")
        return call("publish_execution_alert", alert_id=f["alert_id"], assessment=text)
    return f"Published {f['severity']} {f['alert_type']}."
