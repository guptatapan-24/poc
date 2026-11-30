"""Offline (no-LLM) policy for the Incident Coordinator: a rule-based investigation that follows the same protocol an
LLM is asked to follow, so the ADK's approval interrupt is exercised for real."""

from __future__ import annotations

from typing import Any

from app.adk.offline_model import Conversation, call


def _report_args(f: dict[str, Any], details: dict[str, Any], strategy: dict[str, Any] | None) -> dict[str, Any]:
    alerts = details.get("alerts") or []
    kinds = sorted({a["kind"] for a in alerts})
    rec = f.get("recommendation")
    impact = "No position impact identified."
    if strategy and not strategy.get("error"):
        impact = (f"{strategy['name']}: gross exposure INR {strategy['gross_exposure']:,.0f} "
                  f"({strategy['utilization_pct']}% of its INR {strategy['limits']['max_exposure']:,.0f} limit), "
                  f"unrealised P&L INR {strategy['unrealized_pnl']:,.0f}, "
                  f"{len(strategy.get('open_orders') or [])} working order(s), status {strategy['status']}.")
    if "MARKET_ANOMALY" in kinds and "RISK" in kinds:
        cause = ("An abnormal market move hit a strategy that was close to its limits; the strategy kept trading into "
                 "the move, so exposure and losses grew together.")
    elif "RISK" in kinds:
        cause = "The strategy's own trading pushed it past its risk limits."
    elif "EXECUTION" in kinds:
        cause = "Orders are not completing at the simulated venue as expected."
    else:
        cause = "An abnormal market move without a confirmed portfolio impact."
    return {"incident_id": f["incident_id"],
            "summary": f"{f['title']} ({f['severity']}): {len(alerts)} correlated alert(s) from "
                       f"{', '.join(k.replace('_', ' ').lower() for k in kinds) or 'monitoring'}.",
            "root_cause": cause, "impact": impact,
            "findings": [a["summary"] for a in alerts][:8] or f.get("findings", [])[:8],
            "recommended_actions": ([f"{rec['action_type']} {rec['target_id']}: {rec['rationale']}"] if rec else
                                    ["Continue monitoring; no corrective action is required by policy."]),
            "confidence": "high" if f["severity"] in ("HIGH", "CRITICAL") else "medium"}


def policy(conv: Conversation) -> Any:
    f = conv.facts
    if not f:
        return "The Incident Coordinator acts on incidents raised by the correlation engine; nothing to do."
    rec = f.get("recommendation")
    follow_up = bool(f.get("followup"))
    if not follow_up:
        if not conv.called("get_incident_details"):
            return call("get_incident_details", incident_id=f["incident_id"])
        if f.get("strategy_id") and not conv.called("get_strategy_state"):
            return call("get_strategy_state", strategy_id=f["strategy_id"])
        if not conv.called("submit_incident_report"):
            return call("submit_incident_report", **_report_args(f, conv.last("get_incident_details") or {},
                                                                 conv.last("get_strategy_state")))
    if rec and not conv.called("propose_action"):
        return call("propose_action", incident_id=f["incident_id"], action_type=rec["action_type"],
                    target_id=rec["target_id"], reason=rec["rationale"],
                    risk_assessment=f"Severity {f['severity']}. " + " ".join(f.get("findings", [])[:3]),
                    **({"new_limit": rec["params"]["new_limit"]} if rec.get("params", {}).get("new_limit") else {}))
    proposal = conv.last("propose_action") if rec else None
    if isinstance(proposal, dict) and proposal.get("proposal_id") and proposal.get("status") == "DRAFT" \
            and not conv.called("request_action_approval"):
        return call("request_action_approval", proposal_id=proposal["proposal_id"])
    if conv.errors.get("request_action_approval"):
        return "The reviewer rejected the recommendation; the incident stays open for manual handling."
    result = conv.last("request_action_approval")
    if isinstance(result, dict) and result.get("status") == "approved":
        return f"Approved by {result.get('approved_by')}; action {result.get('action_id')} is queued for the Action Service."
    if isinstance(proposal, dict) and proposal.get("error"):
        return f"No new approval requested: {proposal['error']}."
    return "Investigation complete; no corrective action required by policy."
