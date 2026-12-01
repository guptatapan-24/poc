import { Link } from "react-router-dom";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ago, inr, inrCompact, time } from "../components/format";
import { PageHeader } from "../components/Layout";
import { AXIS, ChartTooltip, legendText, Empty, ErrorNote, GRID, Mono, Panel, SERIES, SeverityBadge, Stat, StatusBadge } from "../components/ui";
import { useLive, useResource } from "../hooks/live";
import type { Incident, Metrics, Overview } from "../types";

const LIVE = ["MarketAnomalyDetected", "RiskAlert", "IncidentCreated", "IncidentUpdated", "IncidentMitigated", "ActionExecuted", "ApprovalRequested", "ApprovalDecided"];

export default function OverviewPage() {
  const { data: o, error } = useResource<Overview>("/api/dashboard/overview", { intervalMs: 3000, onEvents: LIVE });
  const { data: m } = useResource<Metrics>("/api/dashboard/metrics?minutes=30", { intervalMs: 5000, onEvents: LIVE });
  const { data: incidents } = useResource<Incident[]>("/api/incidents?limit=6", { onEvents: LIVE });
  const { recent } = useLive();

  return (
    <>
      <PageHeader title="Overview" subtitle="Paper portfolio, agents and incidents at a glance. All data is simulated." />
      <ErrorNote error={error} />
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 mb-4">
        <Stat label="Portfolio value (gross exposure)" value={o ? inrCompact(o.portfolio_value) : "-"} hint={o ? `Equity ${inrCompact(o.total_equity)}` : undefined} />
        <Stat label="Daily P&L" value={o ? inr(o.daily_pnl) : "-"} tone={o ? (o.daily_pnl >= 0 ? "good" : "bad") : undefined} hint={o ? `Unrealised ${inr(o.unrealized_pnl)}` : undefined} />
        <Stat label="Active strategies" value={o ? `${o.active_strategies} / ${o.total_strategies}` : "-"} tone={o && o.active_strategies < o.total_strategies ? "warn" : undefined} />
        <Stat label="Open orders" value={o?.open_orders ?? "-"} />
        <Stat label="Active incidents" value={o?.active_incidents ?? "-"} tone={o?.active_incidents ? "warn" : undefined} hint={o ? `${o.pending_approvals} awaiting approval` : undefined} />
        <Stat label="High / critical risk alerts" value={o?.critical_risk_alerts ?? "-"} tone={o?.critical_risk_alerts ? "bad" : "good"} />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 mb-4">
        <Panel title="Portfolio performance" subtitle="Total equity across strategies, last 30 minutes (risk-engine snapshots)">
          <div className="h-56">
            {m?.portfolio_series.length ? (
              <ResponsiveContainer>
                <AreaChart data={m.portfolio_series} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
                  <defs>
                    <linearGradient id="eq" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor={SERIES[0]} stopOpacity={0.25} /><stop offset="100%" stopColor={SERIES[0]} stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke={GRID} vertical={false} />
                  <XAxis dataKey="ts" tickFormatter={time} stroke={AXIS} tick={{ fontSize: 11 }} minTickGap={50} />
                  <YAxis domain={["auto", "auto"]} tickFormatter={inrCompact} stroke={AXIS} tick={{ fontSize: 11 }} width={80} />
                  <Tooltip content={<ChartTooltip format={inr} labelFormat={(l) => time(String(l))} />} />
                  <Area type="monotone" dataKey="equity" name="Equity" stroke={SERIES[0]} strokeWidth={2} fill="url(#eq)" isAnimationActive={false} />
                </AreaChart>
              </ResponsiveContainer>
            ) : <Empty>Waiting for the first risk snapshots...</Empty>}
          </div>
        </Panel>

        <Panel title="Market movement" subtitle="Change from previous close by symbol">
          <div className="h-56">
            <ResponsiveContainer>
              <BarChart data={m?.market_movement ?? []} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid stroke={GRID} vertical={false} />
                <XAxis dataKey="symbol" stroke={AXIS} tick={{ fontSize: 11 }} interval={0} />
                <YAxis tickFormatter={(v) => `${v}%`} stroke={AXIS} tick={{ fontSize: 11 }} width={48} />
                <ReferenceLine y={0} stroke="#474747" />
                <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={<ChartTooltip format={(v) => `${v.toFixed(2)}%`} />} />
                <Bar dataKey="change_percent" name="Change" radius={[4, 4, 0, 0]} isAnimationActive={false}>
                  {(m?.market_movement ?? []).map((d) => <Cell key={d.symbol} fill={d.change_percent >= 0 ? SERIES[0] : "#dc3c3d"} />)}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>

        <Panel title="Risk distribution" subtitle="Risk alerts and incidents by severity, last 30 minutes">
          <div className="h-56">
            <ResponsiveContainer>
              <BarChart data={m?.risk_distribution ?? []} margin={{ top: 8, right: 8, left: 0, bottom: 0 }} barGap={2}>
                <CartesianGrid stroke={GRID} vertical={false} />
                <XAxis dataKey="severity" stroke={AXIS} tick={{ fontSize: 11 }} />
                <YAxis allowDecimals={false} stroke={AXIS} tick={{ fontSize: 11 }} width={32} />
                <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={<ChartTooltip />} />
                <Legend wrapperStyle={{ fontSize: 12 }} formatter={legendText} />
                <Bar dataKey="risk_alerts" name="Risk alerts" fill={SERIES[0]} radius={[4, 4, 0, 0]} isAnimationActive={false} />
                <Bar dataKey="incidents" name="Incidents" fill={SERIES[1]} radius={[4, 4, 0, 0]} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>

        <Panel title="Order execution status" subtitle="Orders submitted in the last 30 minutes">
          <div className="h-56">
            <ResponsiveContainer>
              <BarChart data={m?.order_status ?? []} layout="vertical" margin={{ top: 8, right: 24, left: 8, bottom: 0 }}>
                <CartesianGrid stroke={GRID} horizontal={false} />
                <XAxis type="number" allowDecimals={false} stroke={AXIS} tick={{ fontSize: 11 }} />
                <YAxis type="category" dataKey="status" stroke={AXIS} tick={{ fontSize: 11 }} width={120} />
                <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={<ChartTooltip />} />
                <Bar dataKey="count" name="Orders" fill={SERIES[2]} radius={[0, 4, 4, 0]} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <Panel title="Agent health" actions={<Link to="/agents" className="text-xs text-accent">Details</Link>} bodyClass="p-0">
          <table className="w-full text-sm">
            <tbody>
              {(o?.agents ?? []).map((a) => (
                <tr key={a.id} className="border-b border-line last:border-0">
                  <td className="px-4 py-2">{a.name}</td>
                  <td className="px-2 py-2"><StatusBadge status={a.health} /></td>
                  <td className="px-4 py-2 text-right text-xs text-muted">{ago(a.last_execution_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>

        <Panel title="Latest incidents" actions={<Link to="/incidents" className="text-xs text-accent">All</Link>} bodyClass="p-0">
          {incidents?.length ? (
            <ul>
              {incidents.map((i) => (
                <li key={i.id} className="border-b border-line last:border-0">
                  <Link to={`/incidents/${i.id}`} className="flex items-center gap-2 px-4 py-2 hover:bg-raised">
                    <SeverityBadge severity={i.severity} />
                    <span className="text-sm truncate flex-1">{i.title}</span>
                    <StatusBadge status={i.status} />
                  </Link>
                </li>
              ))}
            </ul>
          ) : <Empty>No incidents. Trigger a scenario from the Market Monitor.</Empty>}
        </Panel>

        <Panel title="Live events" actions={<Link to="/events" className="text-xs text-accent">Explorer</Link>} bodyClass="p-0">
          <ul className="max-h-72 overflow-auto">
            {recent.slice(0, 30).map((e) => (
              <li key={e.event_id} className="px-4 py-1.5 border-b border-line last:border-0 flex items-center gap-2 text-xs">
                <span className="text-muted num w-16 shrink-0">{time(e.timestamp)}</span>
                <span className="text-ink truncate">{e.event_type}</span>
                <Mono className="ml-auto truncate">{e.source}</Mono>
              </li>
            ))}
            {!recent.length && <Empty>Waiting for events...</Empty>}
          </ul>
        </Panel>
      </div>
    </>
  );
}
