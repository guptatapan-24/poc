import { ArrowDownRight, ArrowUpRight, Download, Minus, RefreshCw, Wallet } from "lucide-react";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ApprovalCard, TradesTable } from "../components/ApprovalCard";
import { dateTime, inr, inrCompact } from "../components/format";
import { PageHeader } from "../components/Layout";
import { AXIS, Button, ChartTooltip, Empty, ErrorNote, GRID, legendText, Mono, Panel, SERIES, Stat, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import { api } from "../services/api";
import type { RebalancingOverview, ViabilityRow } from "../types";
import { download } from "./Compliance";

const EVENTS = ["HoldingsViabilityAssessed", "RebalancePlanProposed", "RebalanceRunUpdated", "ApprovalDecided", "ActionExecuted", "OrderFilled"];
const COMPONENTS = ["quality", "valuation", "growth", "momentum", "risk"];

function Band({ band }: { band: string }) {
  const cfg = band === "STRONG" ? { cls: "text-up border-good/40", Icon: ArrowUpRight }
    : band === "WEAK" ? { cls: "text-serious border-serious/50 bg-serious/10", Icon: ArrowDownRight } : { cls: "text-muted border-line", Icon: Minus };
  return <span className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-semibold ${cfg.cls}`}><cfg.Icon size={11} aria-hidden />{band}</span>;
}

function Components({ c }: { c: Record<string, number> }) {
  return (
    <div className="flex gap-1.5">
      {COMPONENTS.map((k) => (
        <div key={k} className="w-12" title={`${k}: ${c[k]}`}>
          <div className="h-1.5 rounded bg-raised overflow-hidden"><div className="h-full bg-accent" style={{ width: `${c[k]}%` }} /></div>
          <div className="text-[9px] text-muted mt-0.5 truncate">{k} {Math.round(c[k])}</div>
        </div>
      ))}
    </div>
  );
}

function ViabilityTable({ rows, picks }: { rows: ViabilityRow[]; picks?: Set<string> }) {
  return (
    <table className="w-full text-sm">
      <thead><tr className="border-b border-line"><th className="px-4 py-2">Symbol</th><th className="px-2 py-2">Sector</th><th className="px-2 py-2 text-right">Score</th><th className="px-2 py-2">Band</th><th className="px-2 py-2">Components (0-100)</th><th className="px-4 py-2">Notes</th></tr></thead>
      <tbody>{rows.map((v) => (
        <tr key={v.symbol} className={`border-b border-line last:border-0 ${picks?.has(v.symbol) ? "bg-accent/5" : ""}`}>
          <td className="px-4 py-2"><span className="font-medium">{v.symbol}</span>{picks?.has(v.symbol) && <span className="ml-2 text-[10px] text-accent font-semibold">SUGGESTED PICK</span>}<div className="text-[11px] text-muted">{v.name}</div></td>
          <td className="px-2 py-2 text-xs text-muted">{v.sector}</td>
          <td className="px-2 py-2 text-right num font-semibold">{v.score.toFixed(0)}</td>
          <td className="px-2 py-2"><Band band={v.band} /></td>
          <td className="px-2 py-2"><Components c={v.components} /></td>
          <td className="px-4 py-2 text-xs text-muted">{v.restricted && <span className="text-critical">restricted · </span>}{v.notes.join("; ")}</td>
        </tr>))}</tbody>
    </table>
  );
}

export default function Rebalancer() {
  const { data, error, reload } = useResource<RebalancingOverview>("/api/rebalancing/overview", { intervalMs: 4000, onEvents: EVENTS });
  const [amount, setAmount] = useState("200000");
  const [msg, setMsg] = useState<string | null>(null);
  const plan = data?.latest_plan;
  const st = data?.strategy;
  const picks = new Set((plan?.picks ?? []).map((p) => p.symbol));
  const held = new Set((data?.holdings_viability ?? []).map((v) => v.symbol));
  const candidates = (data?.universe_viability ?? []).filter((v) => !held.has(v.symbol)).slice(0, 8);
  const weights = plan ? Object.keys({ ...plan.metrics.weights_before, ...plan.metrics.weights_after_est }).sort().map((sym) => ({
    symbol: sym, current: +(100 * (plan.metrics.weights_before?.[sym] ?? 0)).toFixed(2), after: +(100 * (plan.metrics.weights_after_est?.[sym] ?? 0)).toFixed(2),
  })) : [];
  const pending = data?.latest_approval?.status === "PENDING" ? data.latest_approval : null;

  async function act(fn: () => Promise<unknown>, ok: string) {
    try { await fn(); setMsg(ok); setTimeout(reload, 1500); } catch (e) { setMsg((e as Error).message); }
  }

  return (
    <>
      <PageHeader title="Portfolio Rebalancer"
        subtitle="Scores holdings' viability, suggests picks, and explains a rule-checked rebalance preview. The PM approves; the OMS runs sells, then buys. Simulated data, not investment advice."
        actions={<>
          <Button onClick={() => act(() => api.post("/api/rebalancing/review"), "Review requested: the rebalancer re-scores the portfolio now.")}><RefreshCw size={14} />Run review now</Button>
          <input value={amount} onChange={(e) => setAmount(e.target.value)} className="w-28 bg-raised border border-line rounded px-2 py-1 text-sm num" aria-label="Amount (INR)" />
          <Button onClick={() => act(() => api.post("/api/portfolio/flows", { amount: Number(amount), note: "Deposit (simulated)" }), "Deposit recorded; a review follows.")}><Wallet size={14} />Deposit</Button>
          <Button variant="ghost" onClick={() => act(() => api.post("/api/portfolio/flows", { amount: -Number(amount), note: "Withdrawal (simulated)" }), "Withdrawal recorded; a review follows.")}>Withdraw</Button>
        </>} />
      <ErrorNote error={error} />
      {msg && <p className="text-xs text-muted mb-3">{msg}</p>}

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3 mb-4">
        <Stat label="Model portfolio" value={st?.name ?? "-"} hint={<Mono>{st?.id}</Mono>} />
        <Stat label="NAV (equity)" value={st ? inrCompact(st.equity) : "-"} hint={st ? `capital ${inrCompact(st.capital)}` : undefined} />
        <Stat label="Cash" value={data ? inrCompact(data.cash) : "-"} />
        <Stat label="Invested" value={st ? inrCompact(st.gross_exposure) : "-"} hint={st ? `${st.utilization_pct}% of the ₹${(st.max_exposure / 1e5).toFixed(0)} L limit` : undefined} />
        <Stat label="Weak holdings" value={(data?.holdings_viability ?? []).filter((v) => v.band === "WEAK").length}
          tone={(data?.holdings_viability ?? []).some((v) => v.band === "WEAK") ? "warn" : "good"} />
      </div>

      {pending && <div className="mb-4"><ApprovalCard approval={pending} onDecided={reload} /></div>}

      <div className="grid grid-cols-1 2xl:grid-cols-2 gap-4 mb-4">
        <Panel title="Holdings viability" subtitle="Deterministic score: quality 25%, valuation 20%, growth 20%, momentum 20%, risk 15%. Bands are neutral: STRONG ≥ 65, NEUTRAL 50-65, WEAK < 50" bodyClass="p-0 overflow-x-auto">
          {data?.holdings_viability.length ? <ViabilityTable rows={data.holdings_viability} /> : <Empty>The first review runs about a minute after start.</Empty>}
        </Panel>
        <Panel title="Candidates not held" subtitle="Best of the 17-name simulated universe; suggested picks highlighted (STRONG, not restricted, at most 2 names per sector)" bodyClass="p-0 overflow-x-auto">
          {candidates.length ? <ViabilityTable rows={candidates} picks={picks} /> : <Empty>No review yet.</Empty>}
        </Panel>
      </div>

      {plan && (
        <div className="grid grid-cols-1 2xl:grid-cols-3 gap-4 mb-4">
          <Panel title={<span className="inline-flex items-center gap-2">Latest plan <Mono>{plan.id}</Mono></span>} className="2xl:col-span-2"
            subtitle={`${plan.trigger} · ${dateTime(plan.created_at)} · explanation by ${plan.analysis_source ?? "-"}`}
            actions={<><StatusBadge status={plan.status} /><Button variant="ghost" title="Record pack" onClick={() => download(`/api/compliance/record-pack/plan/${plan.id}`)}><Download size={13} /></Button></>}>
            <div className="space-y-4">
              {plan.explanation && (
                <div className="text-sm space-y-2">
                  <p>{plan.explanation.summary}</p>
                  {plan.explanation.holdings_commentary.length > 0 && <ul className="list-disc pl-5 text-muted space-y-0.5">{plan.explanation.holdings_commentary.map((c, i) => <li key={i}>{c}</li>)}</ul>}
                  {plan.explanation.picks_rationale.length > 0 && <><div className="text-xs text-muted">Suggested picks</div><ul className="list-disc pl-5 space-y-0.5">{plan.explanation.picks_rationale.map((c, i) => <li key={i}>{c}</li>)}</ul></>}
                  {plan.explanation.risks.length > 0 && <><div className="text-xs text-muted">Risks and constraints</div><ul className="list-disc pl-5 text-muted space-y-0.5">{plan.explanation.risks.map((c, i) => <li key={i}>{c}</li>)}</ul></>}
                </div>
              )}
              <div>
                <div className="text-xs text-muted mb-1">Trades ({plan.metrics.n_sells} sell, {plan.metrics.n_buys} buy) · turnover {plan.metrics.turnover_pct}% of NAV (cap {plan.metrics.turnover_cap_pct}%, one-sided) · est. cost {inr(plan.metrics.est_cost)} · cash after {inr(plan.metrics.cash_after_est)} (buffer {inr(plan.metrics.cash_buffer)})</div>
                {plan.trades.length ? <TradesTable trades={plan.trades} /> : <p className="text-sm text-muted">No trades: nothing outside the engine's bands.</p>}
              </div>
              {plan.suppressed.length > 0 && (
                <div><div className="text-xs text-muted mb-1">Suppressed by engine rules</div><TradesTable trades={plan.suppressed} /></div>)}
            </div>
          </Panel>
          <Panel title="Weights: current vs after the plan" subtitle="% of NAV (estimated after execution)">
            <div className="h-80">
              <ResponsiveContainer>
                <BarChart data={weights} layout="vertical" margin={{ top: 4, right: 12, left: 8, bottom: 0 }} barGap={2}>
                  <CartesianGrid stroke={GRID} horizontal={false} />
                  <XAxis type="number" stroke={AXIS} tick={{ fontSize: 11 }} tickFormatter={(v) => `${v}%`} />
                  <YAxis type="category" dataKey="symbol" stroke={AXIS} tick={{ fontSize: 11 }} width={84} />
                  <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={<ChartTooltip format={(v) => `${v.toFixed(2)}%`} />} />
                  <Legend wrapperStyle={{ fontSize: 12 }} formatter={legendText} />
                  <Bar dataKey="current" name="Current" fill={SERIES[0]} radius={[0, 4, 4, 0]} isAnimationActive={false} />
                  <Bar dataKey="after" name="After plan" fill={SERIES[1]} radius={[0, 4, 4, 0]} isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </Panel>
        </div>
      )}

      <div className="grid grid-cols-1 2xl:grid-cols-2 gap-4">
        <Panel title="Rebalance runs" subtitle="Executed by the OMS: SELLS, then BUYS once sells reach a 0.95 fill ratio; every order passes compliance" bodyClass="p-0">
          {data?.runs.length ? (
            <ul>{data.runs.map((r) => (
              <li key={r.id} className="px-4 py-3 border-b border-line last:border-0 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <Mono className="text-ink">{r.id}</Mono><StatusBadge status={r.status} />
                  <span className="text-xs text-muted">sells {r.sell_fill_ratio != null ? `${Math.round(r.sell_fill_ratio * 100)}%` : "-"} · buys {r.buy_fill_ratio != null ? `${Math.round(r.buy_fill_ratio * 100)}%` : "-"} filled</span>
                  <span className="ml-auto text-xs text-muted">{dateTime(r.started_at)}</span>
                </div>
                {r.report && <p className="mt-1">{r.report.summary}{r.report.next_step && <span className="text-muted"> Next: {r.report.next_step}</span>}</p>}
                <div className="flex flex-wrap gap-x-3 gap-y-0.5 mt-1">{r.orders.map((o) => (
                  <span key={o.id} className="text-[11px] text-muted"><span className={o.side === "BUY" ? "text-accent" : "text-serious"}>{o.side}</span> {o.symbol} {o.filled}/{o.quantity} · {o.status.toLowerCase()}{o.compliance !== "CLEARED" ? ` · compliance ${o.compliance.toLowerCase()}` : ""}</span>))}</div>
              </li>))}</ul>
          ) : <Empty>No runs yet. Approve a plan to start one.</Empty>}
        </Panel>
        <Panel title="Plan history" bodyClass="p-0">
          <table className="w-full text-sm"><tbody>{(data?.plans ?? []).map((p) => (
            <tr key={p.id} className="border-b border-line last:border-0">
              <td className="px-4 py-2 text-xs text-muted">{dateTime(p.created_at)}</td>
              <td className="px-2 py-2"><Mono>{p.id}</Mono></td>
              <td className="px-2 py-2 text-xs">{p.trigger}</td>
              <td className="px-2 py-2 text-xs num">{p.trades} trades</td>
              <td className="px-4 py-2"><StatusBadge status={p.status} /></td>
            </tr>))}</tbody></table>
        </Panel>
      </div>
    </>
  );
}
