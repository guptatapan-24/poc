import { useMemo, useState } from "react";
import { api } from "../services/api";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { dateTime, inr, inrCompact, price, time } from "../components/format";
import { PageHeader } from "../components/Layout";
import { AXIS, Button, ChartTooltip, legendText, Empty, ErrorNote, GRID, Mono, Panel, SERIES, SeverityBadge, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import type { RiskAlert, StrategyRisk } from "../types";

interface RiskResponse {
  strategies: StrategyRisk[];
  series: Record<string, { ts: string; equity: number; exposure: number; drawdown_pct: number }[]>;
  alerts: RiskAlert[];
}

function Meter({ value, limit, label, format }: { value: number; limit: number; label: string; format: (v: number) => string }) {
  const ratio = limit > 0 ? value / limit : 0;
  const tone = ratio > 1 ? "bg-critical" : ratio >= 0.9 ? "bg-warn" : "bg-accent";
  return (
    <div>
      <div className="flex justify-between text-xs mb-1">
        <span className="text-muted">{label}</span>
        <span className="num">{format(value)} <span className="text-muted">/ {format(limit)}</span>
          {ratio > 1 && <span className="text-critical font-semibold ml-1">BREACH</span>}</span>
      </div>
      <div className="h-2 rounded bg-raised overflow-hidden relative">
        <div className={`h-full ${tone}`} style={{ width: `${Math.min(100, ratio * 100)}%` }} />
      </div>
    </div>
  );
}

export default function Risk() {
  const { data, error } = useResource<RiskResponse>("/api/portfolio/risk?minutes=30", { intervalMs: 4000, onEvents: ["RiskAlert", "ActionExecuted"] });
  const strategies = data?.strategies ?? [];

  // One row per snapshot time, one column per strategy: the shape a multi-line chart needs.
  const merged = useMemo(() => {
    const rows = new Map<string, Record<string, number | string>>();
    for (const [sid, points] of Object.entries(data?.series ?? {})) {
      for (const p of points) {
        const r = rows.get(p.ts) ?? { ts: p.ts };
        r[`${sid}:exposure`] = p.exposure;
        r[`${sid}:drawdown`] = p.drawdown_pct;
        rows.set(p.ts, r);
      }
    }
    return [...rows.values()].sort((a, b) => String(a.ts).localeCompare(String(b.ts)));
  }, [data]);

  return (
    <>
      <PageHeader title="Risk Monitor" subtitle="Deterministic risk engine (Risk Analysis Agent). Every figure is computed in code, not by a model." />
      <ErrorNote error={error} />
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 mb-4">
        {strategies.map((s) => (
          <Panel key={s.id} title={s.name} subtitle={<><Mono>{s.id}</Mono> · {s.kind.replace("_", " ")} · {s.mode}</>} actions={<StatusBadge status={s.status} />}>
            <div className="space-y-3">
              <Meter label="Gross exposure" value={s.gross_exposure} limit={s.max_exposure} format={inrCompact} />
              <Meter label="Drawdown" value={s.drawdown_pct} limit={s.max_drawdown_pct} format={(v) => `${v.toFixed(2)}%`} />
              <Meter label={`Concentration${s.top_symbol ? ` (${s.top_symbol})` : ""}`} value={s.concentration_pct} limit={s.max_concentration_pct} format={(v) => `${v.toFixed(1)}%`} />
              <StrategyControl s={s} />
              <div className="grid grid-cols-3 gap-2 text-xs pt-1">
                <div><div className="text-muted">Equity</div><div className="num">{inrCompact(s.equity)}</div></div>
                <div><div className="text-muted">Unrealised</div><div className={`num ${s.unrealized_pnl >= 0 ? "text-up" : "text-critical"}`}>{inr(s.unrealized_pnl)}</div></div>
                <div><div className="text-muted">Daily P&L</div><div className={`num ${s.daily_pnl >= 0 ? "text-up" : "text-critical"}`}>{inr(s.daily_pnl)}</div></div>
              </div>
            </div>
          </Panel>
        ))}
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 mb-4">
        <Panel title="Strategy exposure" subtitle="Gross exposure, last 30 minutes">
          <div className="h-60">
            {merged.length ? (
              <ResponsiveContainer>
                <LineChart data={merged} margin={{ top: 8, right: 12, left: 8, bottom: 0 }}>
                  <CartesianGrid stroke={GRID} vertical={false} />
                  <XAxis dataKey="ts" tickFormatter={time} stroke={AXIS} tick={{ fontSize: 11 }} minTickGap={50} />
                  <YAxis tickFormatter={inrCompact} stroke={AXIS} tick={{ fontSize: 11 }} width={76} domain={["auto", "auto"]} />
                  <Tooltip content={<ChartTooltip format={inr} labelFormat={(l) => time(String(l))} />} />
                  <Legend wrapperStyle={{ fontSize: 12 }} formatter={legendText} />
                  {strategies.map((s, i) => (
                    <Line key={s.id} dataKey={`${s.id}:exposure`} name={s.name} stroke={SERIES[i % SERIES.length]} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            ) : <Empty>Waiting for risk snapshots...</Empty>}
          </div>
        </Panel>
        <Panel title="Drawdown" subtitle="From each strategy's session peak equity, %">
          <div className="h-60">
            {merged.length ? (
              <ResponsiveContainer>
                <LineChart data={merged} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                  <CartesianGrid stroke={GRID} vertical={false} />
                  <XAxis dataKey="ts" tickFormatter={time} stroke={AXIS} tick={{ fontSize: 11 }} minTickGap={50} />
                  <YAxis tickFormatter={(v) => `${v}%`} stroke={AXIS} tick={{ fontSize: 11 }} width={44} />
                  <Tooltip content={<ChartTooltip format={(v) => `${v.toFixed(2)}%`} labelFormat={(l) => time(String(l))} />} />
                  <Legend wrapperStyle={{ fontSize: 12 }} formatter={legendText} />
                  {strategies.map((s, i) => (
                    <Line key={s.id} dataKey={`${s.id}:drawdown`} name={s.name} stroke={SERIES[i % SERIES.length]} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            ) : <Empty>Waiting for risk snapshots...</Empty>}
          </div>
        </Panel>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <Panel title="Positions" bodyClass="p-0 overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="border-b border-line">
              <th className="px-4 py-2">Strategy</th><th className="px-2 py-2">Symbol</th><th className="px-2 py-2 text-right">Qty</th>
              <th className="px-2 py-2 text-right">Avg</th><th className="px-2 py-2 text-right">Last</th>
              <th className="px-2 py-2 text-right">Market value</th><th className="px-4 py-2 text-right">Unrealised</th>
            </tr></thead>
            <tbody>
              {strategies.flatMap((s) => s.positions.map((p) => (
                <tr key={`${s.id}-${p.symbol}`} className="border-b border-line last:border-0">
                  <td className="px-4 py-1.5 text-xs text-muted">{s.id}</td>
                  <td className="px-2 py-1.5">{p.symbol}</td>
                  <td className="px-2 py-1.5 text-right num">{p.quantity}</td>
                  <td className="px-2 py-1.5 text-right num text-muted">{price(p.avg_price)}</td>
                  <td className="px-2 py-1.5 text-right num">{price(p.price)}</td>
                  <td className="px-2 py-1.5 text-right num">{inr(p.market_value)}</td>
                  <td className={`px-4 py-1.5 text-right num ${p.unrealized_pnl >= 0 ? "text-up" : "text-critical"}`}>{inr(p.unrealized_pnl)}</td>
                </tr>
              )))}
            </tbody>
          </table>
        </Panel>

        <Panel title="Risk alerts and limit breaches" bodyClass="p-0 max-h-[32rem] overflow-auto">
          {data?.alerts.length ? (
            <ul>
              {data.alerts.map((a) => (
                <li key={a.id} className="px-4 py-3 border-b border-line last:border-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <SeverityBadge severity={a.severity} />
                    <span className="text-sm font-medium">{a.alert_type.replace(/_/g, " ")}</span>
                    <Mono>{a.strategy_id}</Mono>
                    <StatusBadge status={a.status} />
                    <span className="ml-auto text-xs text-muted">{dateTime(a.created_at)}</span>
                  </div>
                  <p className="text-sm mt-1">{a.description}</p>
                  {a.assessment?.assessment && <p className="text-sm text-muted mt-1">{a.assessment.assessment}</p>}
                  {a.assessment?.recommended_mitigation && <p className="text-xs mt-1"><span className="text-muted">Recommended: </span>{a.assessment.recommended_mitigation}</p>}
                  <div className="text-[11px] text-faint mt-1">analysis: {a.analysis_source}</div>
                </li>
              ))}
            </ul>
          ) : <Empty>No risk alerts. Every strategy is within its limits.</Empty>}
        </Panel>
      </div>
    </>
  );
}

/** Activation and limit changes are a PM's request; the Compliance Agent's pre-activation checkpoint must clear them
 *  (suitability, mode and registration, parameter bands) before the Action Service applies them. */
function StrategyControl({ s }: { s: StrategyRisk }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState("PAPER");
  const [limit, setLimit] = useState(String(s.max_exposure / 1e5));
  const [msg, setMsg] = useState<string | null>(null);
  async function submit() {
    try {
      const r = await api.post<{ action_id: string }>(`/api/strategies/${s.id}/activate`, { mode, max_exposure: Number(limit) * 1e5 });
      setMsg(`Sent to compliance (${r.action_id}). See the Compliance Center.`);
    } catch (e) { setMsg((e as Error).message); }
  }
  if (!open) {
    return <Button variant="ghost" onClick={() => setOpen(true)}>{s.status === "ACTIVE" ? "Change limits / mode" : "Request activation"}</Button>;
  }
  return (
    <div className="rounded border border-line p-2 space-y-2 text-xs">
      <div className="flex items-center gap-2">
        <label className="text-muted">Mode</label>
        <select value={mode} onChange={(e) => setMode(e.target.value)} className="bg-raised border border-line rounded px-1.5 py-0.5"><option>PAPER</option><option>LIVE</option></select>
        <label className="text-muted ml-2">Exposure limit (₹ L)</label>
        <input value={limit} onChange={(e) => setLimit(e.target.value)} className="w-16 bg-raised border border-line rounded px-1.5 py-0.5 num" />
        <Button variant="primary" onClick={submit}>{s.status === "ACTIVE" ? "Request change" : "Request activation"}</Button>
      </div>
      <p className="text-muted">The Compliance Agent checks suitability, mode and the profile's parameter bands first.</p>
      {msg && <p className="text-ink">{msg}</p>}
    </div>
  );
}
