"""Portfolio Rebalancer worker (Finflock framework §6.5 "Rebalancing Agent", figure 10).

Triggers: a scheduled review (REBALANCE_REVIEW_SECONDS, and once shortly after start), a PM's request
(RebalanceReviewRequested), a deposit or withdrawal (CashFlowRecorded), and a market anomaly on a held symbol.

review(): code scores the universe, picks, builds targets and the rule-checked preview (app/services/viability.py,
app/services/rebalance.py). No trades -> NO_ACTION, nothing for the model to do. Trades -> an ADK run explains the
preview and requests the PM's approval (ADK interrupt). Approved -> the Action Service starts a run; the OMS executes
SELLS then BUYS; COMPLETE or BLOCKED comes back as RebalanceRunUpdated and an ADK run explains the outcome.
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.adk.offline_model import facts_block
from app.agents.common import AgentWorker
from app.agents.rebalancer_agent import offline
from app.agents.rebalancer_agent.tools import build_tools
from app.core.ids import new_id
from app.events import topics
from app.events.schemas import EventEnvelope, PortfolioPayload, make_event
from app.models import Approval, Instrument, MarketData, Position, RebalancePlan, RebalanceRun, RestrictedSecurity, Strategy
from app.services.audit import audit
from app.services.rebalance import HoldingView, build_targets, plan_trades
from app.services.viability import InstrumentView, score_universe

log = logging.getLogger("marketops.rebalancer_agent")
MODEL_PORTFOLIO = "STRAT-CORE-04"
WINDOW_MINUTES = 30
INSTRUCTION = ("A portfolio review produced a rebalance preview. Explain it and request the portfolio manager's "
               "approval.")
FOLLOWUP = "The preview still has no approval request. Call propose_rebalance, then request_rebalance_approval."
RUN_INSTRUCTION = "A rebalance run finished. Report what happened and, if it was blocked, the next step."
OPEN_PLAN = ("PROPOSED", "APPROVED", "EXECUTING")


class RebalancerAgentWorker(AgentWorker):
    agent_id = "rebalancer_agent"
    package = "rebalancer_agent"
    name = "Portfolio Rebalancer"
    description = ("Scores holdings' viability, suggests picks, explains a rule-checked rebalance preview; the PM "
                   "approves before anything trades.")
    authority = "L2 prepare · runs need the PM (L3 in PAPER: later phase)"
    topics = [topics.PORTFOLIO_EVENTS, topics.MARKET_ANOMALIES, topics.APPROVAL_EVENTS]

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.lock = asyncio.Lock()
        self.last_review: datetime | None = None
        self.started = datetime.now(UTC)

    def tools(self) -> list[Any]:
        return build_tools(self.deps)

    def policy(self) -> Any:
        return offline.policy

    async def handle(self, event: EventEnvelope) -> None:
        t, p = event.event_type, event.payload
        if t == "RebalanceReviewRequested":
            await self.review(f"requested by {p.get('by') or 'PM'}", event.correlation_id)
        elif t == "CashFlowRecorded":
            await self.review(f"cash flow of ₹{p.get('amount', 0):,.0f}", event.correlation_id)
        elif t == "RebalanceRunUpdated" and p.get("status") in ("COMPLETE", "BLOCKED"):
            await self.explain_run(p["run_id"], event.correlation_id)
        elif t == "MarketAnomalyDetected":
            async with self.sessions() as s:
                held = (await s.execute(select(Position.id).where(Position.strategy_id == MODEL_PORTFOLIO,
                                                                  Position.symbol == p["symbol"],
                                                                  Position.quantity > 0))).first()
            if held:
                await self.review(f"market anomaly on holding {p['symbol']}", event.correlation_id)
        elif t == "ApprovalDecided":
            await self.on_decision(event)

    async def background(self) -> None:
        while True:
            await asyncio.sleep(15)
            now = datetime.now(UTC)
            due = (self.last_review is None and now - self.started > timedelta(seconds=75)) or \
                  (self.last_review is not None
                   and now - self.last_review > timedelta(seconds=self.settings.rebalance_review_seconds))
            if due:
                try:
                    await self.review("scheduled review")
                except Exception:  # noqa: BLE001
                    log.exception("scheduled review failed")

    # ---- the review --------------------------------------------------------------------------------------------
    async def review(self, trigger: str, correlation_id: str | None = None) -> str | None:
        async with self.lock:
            self.last_review = datetime.now(UTC)
            async with self.sessions() as s:
                if (await s.execute(select(RebalancePlan.id).where(RebalancePlan.strategy_id == MODEL_PORTFOLIO,
                                                                   RebalancePlan.status.in_(OPEN_PLAN)))).first():
                    log.info("review skipped (%s): a plan is already awaiting approval or executing", trigger)
                    return None
                strat = await s.get(Strategy, MODEL_PORTFOLIO)
                if strat is None:
                    return None
                instruments = (await s.execute(select(Instrument))).scalars().all()
                positions = (await s.execute(select(Position).where(Position.strategy_id == MODEL_PORTFOLIO))).scalars().all()
                restricted = set((await s.execute(select(RestrictedSecurity.symbol))).scalars().all())
                since = datetime.now(UTC) - timedelta(minutes=WINDOW_MINUTES)
                ticks = (await s.execute(select(MarketData.symbol, MarketData.price).where(MarketData.ts >= since)
                                         .order_by(MarketData.ts))).all()
            series: dict[str, list[float]] = {}
            for sym, price in ticks:
                series.setdefault(sym, []).append(float(price))
            universe = []
            for i in instruments:
                pts = series.get(i.symbol) or [float(i.last_price)]
                rets = [math.log(b / a) for a, b in zip(pts, pts[1:]) if a > 0 and b > 0]
                high = float(i.day_high) or float(i.last_price)
                universe.append(InstrumentView(
                    i.symbol, i.name, i.sector, float(i.last_price), i.pe, i.roe, i.debt_equity, i.eps_growth,
                    i.dividend_yield, window_return_pct=(pts[-1] - pts[0]) / pts[0] * 100,
                    volatility=statistics.stdev(rets) if len(rets) > 2 else 0.0,
                    below_high_pct=max(0.0, (high - float(i.last_price)) / high * 100)))
            viability = score_universe(universe, restricted)
            prices = {i.symbol: float(i.last_price) for i in instruments}
            holdings = [HoldingView(p.symbol, p.quantity, prices.get(p.symbol, 0.0), float(p.avg_price))
                        for p in positions if p.quantity > 0]
            realized = sum(float(p.realized_pnl) for p in positions)
            cost_basis = sum(p.quantity * float(p.avg_price) for p in positions)
            unrealized = sum(h.value for h in holdings) - sum(h.quantity * h.avg_price for h in holdings)
            nav = float(strat.capital) + realized + unrealized
            cash = float(strat.capital) + realized - cost_basis
            targets, exits, picks = build_targets(viability, holdings)
            trades, suppressed, metrics = plan_trades(nav=nav, cash=cash, max_exposure=float(strat.max_exposure),
                                                      holdings=holdings, targets=targets, prices=prices,
                                                      restricted=restricted)
            metrics["exits"] = exits
            corr = correlation_id or f"rebal-{datetime.now(UTC):%Y%m%d%H%M%S}"
            plan = RebalancePlan(id=new_id("RBP"), strategy_id=MODEL_PORTFOLIO,
                                 status="PROPOSED" if trades else "NO_ACTION", trigger=trigger,
                                 viability=[v.as_dict() for v in viability], picks=picks, targets=targets,
                                 trades=trades, suppressed=suppressed, metrics=metrics, correlation_id=corr)
            weak = [v.symbol for v in viability if v.band == "WEAK" and v.symbol in {h.symbol for h in holdings}]
            if not trades:
                plan.explanation = {"summary": f"No rebalance needed ({trigger}): every holding is within its band "
                                               "or the trades were suppressed by the engine's rules.",
                                    "holdings_commentary": [], "picks_rationale": [], "risks": []}
                plan.analysis_source = "deterministic"
            async with self.sessions() as s, s.begin():
                s.add(plan)
                audit(s, actor=self.agent_id, actor_type="agent", action="PORTFOLIO_REVIEWED", entity_type="rebalance_plan",
                      entity_id=plan.id, correlation_id=corr, trigger=trigger, weak=weak, trades=len(trades),
                      suppressed=len(suppressed))
            await self.publisher.publish(make_event("HoldingsViabilityAssessed", PortfolioPayload(
                strategy_id=MODEL_PORTFOLIO, plan_id=plan.id, status=plan.status,
                summary=f"{trigger}: weak holdings {', '.join(weak) or 'none'}; picks "
                        f"{', '.join(p['symbol'] for p in picks) or 'none'}; {len(trades)} trade(s)",
                data={"weak": weak, "picks": [p["symbol"] for p in picks], "trades": len(trades)}),
                source=self.agent_id, correlation_id=corr), key=MODEL_PORTFOLIO)
            if trades:
                await self._propose(plan.id, trigger, corr)
            return plan.id

    async def _propose(self, plan_id: str, trigger: str, corr: str) -> None:
        facts = {"plan_id": plan_id, "strategy_id": MODEL_PORTFOLIO, "trigger": trigger, "simulated": True}
        requested: list[str] = []
        try:
            out = await self.runtime.run(f"{INSTRUCTION}\n{facts_block(facts)}", purpose="explain_rebalance",
                                         correlation_id=corr)
            requested = await self.register_approvals(out.run)
            if not requested and self.runtime.fallback is not None:
                out = await self.runtime.run(f"{FOLLOWUP}\n{facts_block({**facts, 'followup': True})}",
                                             purpose="request_rebalance_followup", correlation_id=corr,
                                             use_fallback=True)
                requested = await self.register_approvals(out.run)
        except Exception:  # noqa: BLE001
            log.exception("rebalance proposal failed")
        async with self.sessions() as s, s.begin():
            plan = await s.get(RebalancePlan, plan_id, with_for_update=True)
            if plan is not None and requested:
                ap = await s.get(Approval, requested[0])
                plan.adk_run_id = ap.adk_run_id if ap else None
            elif plan is not None and plan.status == "PROPOSED":
                plan.status = "SUPERSEDED"  # no approval could be requested; the next review starts over
        if requested:
            await self.publisher.publish(make_event("RebalancePlanProposed", PortfolioPayload(
                strategy_id=MODEL_PORTFOLIO, plan_id=plan_id, status="PROPOSED",
                summary=f"Rebalance preview {plan_id} awaits the PM's approval"),
                source=self.agent_id, correlation_id=corr), key=MODEL_PORTFOLIO)

    async def after_decision(self, approval: Approval) -> None:
        if approval.kind != "REBALANCE" or approval.status not in ("REJECTED", "EXPIRED"):
            return
        async with self.sessions() as s, s.begin():
            plan = await s.get(RebalancePlan, approval.subject_id, with_for_update=True)
            if plan is not None and plan.status == "PROPOSED":
                plan.status = "REJECTED"

    # ---- after a run -------------------------------------------------------------------------------------------
    async def explain_run(self, run_id: str, corr: str) -> None:
        async with self.sessions() as s:
            run = await s.get(RebalanceRun, run_id)
        if run is None or run.report is not None:
            return
        facts = {"run_id": run_id, "plan_id": run.plan_id, "status": run.status, "blocked_reason": run.blocked_reason,
                 "simulated": True}
        try:
            await self.runtime.run(f"{RUN_INSTRUCTION}\n{facts_block(facts)}", purpose="explain_rebalance_run",
                                   correlation_id=corr)
        except Exception:  # noqa: BLE001
            log.exception("run explanation failed")
        async with self.sessions() as s, s.begin():
            run = await s.get(RebalanceRun, run_id, with_for_update=True)
            if run is not None and run.report is None:
                run.report = {"summary": run.blocked_reason or f"Run {run.status}", "next_step": "",
                              "analysis_source": "deterministic_fallback"}
