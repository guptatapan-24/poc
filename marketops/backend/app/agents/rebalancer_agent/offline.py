"""Offline (no-LLM) policy for the Portfolio Rebalancer: explains the deterministic preview and asks for approval."""

from __future__ import annotations

from typing import Any

from app.adk.offline_model import Conversation, call


def _explanation(f: dict[str, Any], via: dict[str, Any], prev: dict[str, Any]) -> dict[str, Any]:
    exits = via.get("exits") or []
    picks = via.get("picks") or []
    m = prev.get("metrics") or {}
    kept = [h for h in via.get("holdings") or [] if h["symbol"] not in {e["symbol"] for e in exits}]
    commentary = [f"{e['symbol']}: exit, {e['reason']}." for e in exits]
    commentary += [f"{h['symbol']}: kept, {h['band']} ({h['score']:.0f}); strongest on "
                   f"{max(h['components'], key=lambda k: h['components'][k])}." for h in kept]
    rationale = [f"{p['symbol']} ({p['sector']}): {p['band']} viability {p['score']:.0f}, strongest on "
                 f"{p['strongest_component']}" + (f"; {', '.join(p['notes'])}" if p.get("notes") else "") + "."
                 for p in picks]
    suppressed = prev.get("suppressed") or []
    reasons = sorted({x["reason"] for x in suppressed})
    risks = [f"Turnover {m.get('turnover_pct')}% of NAV against a {m.get('turnover_cap_pct')}% cap; estimated cost "
             f"₹{m.get('est_cost', 0):,.0f}.",
             "Sells run first; buys are released only after sells reach a 0.95 fill ratio."]
    if reasons:
        risks.append(f"{len(suppressed)} trade(s) suppressed by engine rules ({', '.join(reasons)}).")
    summary = (f"Review of {f['strategy_id']} ({f.get('trigger')}): {len(exits)} holding(s) in the WEAK viability band "
               f"or restricted are exited, {len(picks)} suggested pick(s) are added, and the rest is re-weighted by "
               f"viability. {m.get('n_sells', 0)} sell(s) and {m.get('n_buys', 0)} buy(s). Simulated data; not advice.")
    return {"plan_id": f["plan_id"], "summary": summary, "holdings_commentary": commentary,
            "picks_rationale": rationale, "risks": risks}


def policy(conv: Conversation) -> Any:
    f = conv.facts
    if not f:
        return "The Portfolio Rebalancer reviews the model portfolio on a schedule or on request."
    if f.get("run_id"):
        if not conv.called("get_rebalance_run"):
            return call("get_rebalance_run", run_id=f["run_id"])
        if not conv.called("submit_run_report"):
            run = conv.last("get_rebalance_run") or {}
            if run.get("status") == "COMPLETE":
                return call("submit_run_report", run_id=f["run_id"],
                            summary=f"Rebalance complete: sells filled {run.get('sell_fill_ratio')}, buys filled "
                                    f"{run.get('buy_fill_ratio')}. The portfolio now matches its targets within the "
                                    "engine's rules.", next_step="")
            held = [o["symbol"] for o in run.get("orders") or [] if o.get("compliance") in ("HELD", "REJECTED")]
            step = ("Ask compliance to review the held order(s) for " + ", ".join(sorted(set(held))) +
                    ", then run a fresh review." if held else
                    "Check the venue (gateway) and run a fresh review once orders fill normally.")
            return call("submit_run_report", run_id=f["run_id"], summary=f"Rebalance BLOCKED: {run.get('blocked_reason')}.",
                        next_step=step)
        return "Run report stored."
    if not f.get("followup"):
        if not conv.called("get_portfolio_viability"):
            return call("get_portfolio_viability", plan_id=f["plan_id"])
        if not conv.called("get_rebalance_preview"):
            return call("get_rebalance_preview", plan_id=f["plan_id"])
        if not conv.called("submit_rebalance_explanation"):
            return call("submit_rebalance_explanation", **_explanation(f, conv.last("get_portfolio_viability") or {},
                                                                       conv.last("get_rebalance_preview") or {}))
    if not conv.called("propose_rebalance"):
        return call("propose_rebalance", plan_id=f["plan_id"])
    proposal = conv.last("propose_rebalance")
    if isinstance(proposal, dict) and proposal.get("proposal_id") and proposal.get("status") == "DRAFT" \
            and not conv.called("request_rebalance_approval"):
        return call("request_rebalance_approval", proposal_id=proposal["proposal_id"])
    if conv.errors.get("request_rebalance_approval"):
        return "The portfolio manager declined the rebalance; nothing was traded."
    result = conv.last("request_rebalance_approval")
    if isinstance(result, dict) and result.get("status") == "approved":
        return f"Approved by {result.get('approved_by')}; the OMS runs it: sells first, then buys."
    return "No rebalance requested."
