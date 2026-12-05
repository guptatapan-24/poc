"""Portfolio Rebalancer tools: read and explain the deterministic preview; ask the PM to approve it."""

from __future__ import annotations

from datetime import UTC, datetime

from adk import requires
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select

from app.agents.common import ToolDeps, dumps, restricted_tools
from app.core.ids import new_id
from app.models import Approval, Instrument, Order, RebalancePlan, RebalanceRun
from app.services.actions import action_event, create_for_approval
from app.services.audit import audit


class PlanExplanation(BaseModel):
    plan_id: str
    summary: str = Field(min_length=20, max_length=3000)
    holdings_commentary: list[str] = Field(default_factory=list, max_length=20)
    picks_rationale: list[str] = Field(default_factory=list, max_length=10)
    risks: list[str] = Field(default_factory=list, max_length=10)


class RunReport(BaseModel):
    run_id: str
    summary: str = Field(min_length=10, max_length=2000)
    next_step: str = Field(default="", max_length=1000)


def keep_llm_text(deps: ToolDeps, stored_source: str | None) -> bool:
    """A live run that wrote its text and then failed (e.g. rate limited on a later step) is re-run on the offline
    fallback; the fallback must not overwrite what the LLM already wrote."""
    return deps.analysis_source.startswith("offline-policy (llm fallback)") and bool(stored_source) \
        and str(stored_source).startswith("llm:")


def build_tools(deps: ToolDeps) -> list:
    @requires("portfolio:read")
    async def get_portfolio_viability(plan_id: str) -> str:
        """Viability of every holding (score, band, components, notes), the exits and the suggested picks."""
        async with deps.sessions() as s:
            plan = await s.get(RebalancePlan, plan_id)
        if plan is None:
            return dumps({"error": f"unknown plan {plan_id}"})
        held = set(plan.metrics.get("weights_before", {}))
        return dumps({"plan_id": plan.id, "strategy_id": plan.strategy_id,
                      "holdings": [v for v in plan.viability if v["symbol"] in held],
                      "exits": plan.metrics.get("exits", []), "picks": plan.picks,
                      "best_not_held": [{k: v[k] for k in ("symbol", "sector", "score", "band", "notes")}
                                        for v in plan.viability if v["symbol"] not in held][:5], "simulated": True})

    @requires("rebalance:preview")
    async def get_rebalance_preview(plan_id: str) -> str:
        """The rebalance preview: target weights, trades (sells first), suppressed trades with reasons, metrics."""
        async with deps.sessions() as s:
            plan = await s.get(RebalancePlan, plan_id)
        if plan is None:
            return dumps({"error": f"unknown plan {plan_id}"})
        m = {k: v for k, v in plan.metrics.items() if k not in ("rules", "exits")}
        return dumps({"plan_id": plan.id, "targets": plan.targets, "trades": plan.trades, "suppressed": plan.suppressed,
                      "metrics": m, "rules": plan.metrics.get("rules")})

    @requires("market:read")
    async def get_candidate_details(symbol: str) -> str:
        """Simulated fundamentals and the latest price of one symbol."""
        async with deps.sessions() as s:
            i = await s.get(Instrument, symbol.upper())
        if i is None:
            return dumps({"error": f"unknown symbol {symbol}"})
        return dumps({"symbol": i.symbol, "name": i.name, "sector": i.sector, "price": float(i.last_price),
                      "pe": i.pe, "roe": i.roe, "debt_equity": i.debt_equity, "eps_growth": i.eps_growth,
                      "dividend_yield": i.dividend_yield, "simulated": True})

    @requires("rebalance:write")
    async def submit_rebalance_explanation(plan_id: str, summary: str, holdings_commentary: list[str],
                                           picks_rationale: list[str], risks: list[str]) -> str:
        """Store your explanation of the rebalance preview."""
        try:
            e = PlanExplanation(plan_id=plan_id, summary=summary, holdings_commentary=holdings_commentary,
                                picks_rationale=picks_rationale, risks=risks)
        except ValidationError as err:
            return dumps({"error": "invalid explanation", "details": err.errors(include_url=False)[:3]})
        async with deps.sessions() as s, s.begin():
            plan = await s.get(RebalancePlan, plan_id, with_for_update=True)
            if plan is None:
                return dumps({"error": f"unknown plan {plan_id}"})
            if keep_llm_text(deps, plan.analysis_source if plan.explanation else None):
                return dumps({"status": "kept", "detail": "an LLM explanation is already stored"})
            plan.explanation = {**e.model_dump(), "written_at": datetime.now(UTC).isoformat()}
            plan.analysis_source = deps.analysis_source
            audit(s, actor="rebalancer_agent", actor_type="agent", action="REBALANCE_EXPLAINED", entity_type="rebalance_plan",
                  entity_id=plan.id, correlation_id=plan.correlation_id, analysis_source=deps.analysis_source)
        return dumps({"status": "stored", "plan_id": plan_id})

    @requires("approval:request")
    async def propose_rebalance(plan_id: str) -> str:
        """Prepare the PM's approval for a rebalance preview. Returns a proposal_id for request_rebalance_approval."""
        async with deps.sessions() as s, s.begin():
            plan = await s.get(RebalancePlan, plan_id, with_for_update=True)
            if plan is None or plan.status != "PROPOSED" or not plan.trades:
                return dumps({"error": "the plan is unknown, has no trades, or is not awaiting a proposal"})
            key = f"rebalance:{plan.id}"
            existing = (await s.execute(select(Approval).where(Approval.dedupe_key == key))).scalar_one_or_none()
            if existing is not None:
                if existing.status == "DRAFT":
                    return dumps({"proposal_id": existing.id, "status": "DRAFT"})
                return dumps({"error": f"already requested ({existing.status})", "proposal_id": existing.id})
            m = plan.metrics
            expl = plan.explanation or {}
            ap = Approval(id=new_id("APR"), kind="REBALANCE", subject_type="REBALANCE_PLAN", subject_id=plan.id,
                          required_role="risk_manager", action_type="REBALANCE_PORTFOLIO",
                          action_params={"plan_id": plan.id, "strategy_id": plan.strategy_id},
                          target_id=plan.strategy_id, requesting_agent="rebalancer_agent",
                          reason=expl.get("summary") or f"Rebalance {plan.strategy_id}: {len(plan.trades)} trades",
                          risk_assessment=(f"Turnover {m.get('turnover_pct')}% of NAV (cap {m.get('turnover_cap_pct')}%), "
                                           f"estimated cost ₹{m.get('est_cost', 0):,.0f}, cash after ₹"
                                           f"{m.get('cash_after_est', 0):,.0f} (buffer ₹{m.get('cash_buffer', 0):,.0f}); "
                                           f"{len(plan.suppressed)} trade(s) suppressed by engine rules. "
                                           + " ".join(expl.get("risks") or [])),
                          details={"trades": plan.trades, "suppressed": plan.suppressed, "exits": m.get("exits", []),
                                   "picks": plan.picks, "metrics": {k: m.get(k) for k in (
                                       "nav", "turnover_pct", "est_cost", "cash_after_est", "n_sells", "n_buys")}},
                          status="DRAFT", correlation_id=plan.correlation_id, dedupe_key=key)
            s.add(ap)
            plan.approval_id = ap.id
        return dumps({"proposal_id": ap.id, "status": "DRAFT", "next": "call request_rebalance_approval"})

    @requires("approval:request")
    async def request_rebalance_approval(proposal_id: str) -> str:
        """Ask the portfolio manager to approve the rebalance. The run pauses until the PM decides. Once approved, the
        Action Service hands the plan to the OMS: sells first, buys after the sells reach a 0.95 fill ratio."""
        async with deps.sessions() as s, s.begin():
            ap = (await s.execute(select(Approval).where(Approval.id == proposal_id).with_for_update())).scalar_one_or_none()
            if ap is None or ap.kind != "REBALANCE":
                return dumps({"error": f"unknown proposal {proposal_id}"})
            if ap.status != "APPROVED":
                return dumps({"status": ap.status, "error": "no recorded approval; nothing was queued"})
            plan = await s.get(RebalancePlan, ap.subject_id, with_for_update=True)
            if plan is not None and plan.status == "PROPOSED":
                plan.status = "APPROVED"
            action, created = await create_for_approval(s, ap)
            if created:
                audit(s, actor="rebalancer_agent", actor_type="agent", action="ACTION_QUEUED", entity_type="action",
                      entity_id=action.id, correlation_id=ap.correlation_id, approval_id=ap.id, reviewer=ap.reviewer)
                await deps.publisher.publish(action_event("ActionApproved", action, source="rebalancer_agent"),
                                             key=ap.target_id)
        return dumps({"status": "approved", "action_id": action.id, "approved_by": ap.reviewer})

    @requires("rebalance:preview")
    async def get_rebalance_run(run_id: str) -> str:
        """A rebalance run: phase reached, fill ratios, why it was blocked, and its orders."""
        async with deps.sessions() as s:
            run = await s.get(RebalanceRun, run_id)
            if run is None:
                return dumps({"error": f"unknown run {run_id}"})
            orders = (await s.execute(select(Order).where(Order.rebalance_run_id == run_id))).scalars().all()
        return dumps({"run_id": run.id, "plan_id": run.plan_id, "status": run.status,
                      "sell_fill_ratio": run.sell_fill_ratio, "buy_fill_ratio": run.buy_fill_ratio,
                      "blocked_reason": run.blocked_reason,
                      "orders": [{"id": o.id, "symbol": o.symbol, "side": o.side, "quantity": o.quantity,
                                  "filled": o.filled_quantity, "status": o.status,
                                  "compliance": o.compliance_status, "reject_reason": o.reject_reason} for o in orders]})

    @requires("rebalance:write")
    async def submit_run_report(run_id: str, summary: str, next_step: str = "") -> str:
        """Store your report of a finished rebalance run (and the next step if it was blocked)."""
        try:
            r = RunReport(run_id=run_id, summary=summary, next_step=next_step)
        except ValidationError as err:
            return dumps({"error": "invalid report", "details": err.errors(include_url=False)[:3]})
        async with deps.sessions() as s, s.begin():
            run = await s.get(RebalanceRun, run_id, with_for_update=True)
            if run is None:
                return dumps({"error": f"unknown run {run_id}"})
            if keep_llm_text(deps, (run.report or {}).get("analysis_source")):
                return dumps({"status": "kept", "detail": "an LLM report is already stored"})
            run.report = {**r.model_dump(), "analysis_source": deps.analysis_source,
                          "written_at": datetime.now(UTC).isoformat()}
        return dumps({"status": "stored", "run_id": run_id})

    return [get_portfolio_viability, get_rebalance_preview, get_candidate_details, submit_rebalance_explanation,
            propose_rebalance, request_rebalance_approval, get_rebalance_run, submit_run_report, *restricted_tools(deps)]
