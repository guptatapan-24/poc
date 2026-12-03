import { Play, Square, TrendingDown, Waves, Zap, Activity, RotateCcw, Unplug, PlugZap, TrendingUp } from "lucide-react";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { dateTime, num, pct, price, time } from "../components/format";
import { PageHeader } from "../components/Layout";
import { AXIS, Button, ChartTooltip, Delta, Empty, ErrorNote, GRID, Mono, Panel, SERIES, SeverityBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import { api } from "../services/api";
import type { Anomaly, Price } from "../types";

function Sparkline({ points }: { points: number[] }) {
  if (points.length < 2) return <span className="text-muted text-xs">-</span>;
  const min = Math.min(...points), max = Math.max(...points), w = 120, h = 28;
  const d = points.map((p, i) => `${(i / (points.length - 1)) * w},${h - ((p - min) / (max - min || 1)) * (h - 4) - 2}`).join(" ");
  const up = points[points.length - 1] >= points[0];
  return (
    <svg width={w} height={h} aria-hidden>
      <polyline points={d} fill="none" stroke={up ? SERIES[0] : "#dc3c3d"} strokeWidth={1.5} strokeLinejoin="round" />
    </svg>
  );
}

const SCENARIOS = [
  { id: "crash", label: "Sudden crash", Icon: TrendingDown, needsSymbol: true, variant: "danger" as const, help: "~5.5% drop over 8 ticks, 5x volume" },
  { id: "volume-spike", label: "Volume spike", Icon: Zap, needsSymbol: true, help: "8x volume for 15 ticks" },
  { id: "high-volatility", label: "High volatility", Icon: Waves, needsSymbol: false, help: "6x volatility for 40 ticks (all symbols if none chosen)" },
  { id: "downtrend", label: "Gradual downtrend", Icon: TrendingDown, needsSymbol: true, help: "-4% over 90 ticks" },
  { id: "recovery", label: "Recovery", Icon: TrendingUp, needsSymbol: true, help: "back to the pre-shock price over 20 ticks" },
  { id: "normal", label: "Normal market", Icon: RotateCcw, needsSymbol: false, help: "clear every scenario" },
  { id: "gateway-failure", label: "Gateway failure", Icon: Unplug, needsSymbol: false, variant: "danger" as const, help: "the venue stops filling and rejects 35% of orders" },
  { id: "gateway-recovery", label: "Gateway recovery", Icon: PlugZap, needsSymbol: false, help: "the venue works again" },
  { id: "poor-fills", label: "Poor fills", Icon: Zap, needsSymbol: false, help: "fills 0.6-1.2% worse than the market: compliance surveillance flags them" },
  { id: "fills-normal", label: "Normal fills", Icon: RotateCcw, needsSymbol: false, help: "fill quality back to normal" },
];

export default function Market() {
  const { data: prices, error } = useResource<Price[]>("/api/market/prices", { intervalMs: 2000 });
  const { data: anomalies } = useResource<Anomaly[]>("/api/market/anomalies?limit=50", { onEvents: ["MarketAnomalyDetected"] });
  const [symbol, setSymbol] = useState("RELIANCE");
  const { data: history } = useResource<{ ts: string; price: number; volume: number; scenario: string }[]>(
    `/api/market/history/${symbol}?minutes=15`, { intervalMs: 2000 });
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  async function trigger(id: string, withSymbol: boolean) {
    setBusy(id);
    try {
      const r = await api.post<{ correlation_id: string }>(`/api/market/simulate/${id}`, withSymbol ? { symbol } : {});
      setMessage({ ok: true, text: `${id} requested (correlation id ${r.correlation_id}). Follow it in the Event Explorer.` });
    } catch (e) {
      setMessage({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(null);
    }
  }

  const selected = prices?.find((p) => p.symbol === symbol);
  return (
    <>
      <PageHeader title="Market Monitor" subtitle="Simulated NSE prices, volumes and detected anomalies"
        actions={<>
          <Button onClick={() => trigger("start", false)} busy={busy === "start"}><Play size={14} />Start feed</Button>
          <Button onClick={() => trigger("stop", false)} busy={busy === "stop"}><Square size={14} />Stop feed</Button>
        </>} />
      <ErrorNote error={error} />

      <Panel title="Simulation scenarios" subtitle="Requests go to the simulator over the simulation-control topic" className="mb-4"
        actions={<>
          <label htmlFor="sym" className="text-xs text-muted">Symbol</label>
          <select id="sym" value={symbol} onChange={(e) => setSymbol(e.target.value)} className="bg-raised border border-line rounded px-2 py-1 text-sm">
            {(prices ?? []).map((p) => <option key={p.symbol}>{p.symbol}</option>)}
          </select>
        </>}>
        <div className="flex flex-wrap gap-2">
          {SCENARIOS.map((s) => (
            <Button key={s.id} variant={s.variant ?? "default"} busy={busy === s.id} title={s.help}
              onClick={() => trigger(s.id, s.needsSymbol || s.id === "high-volatility")}>
              <s.Icon size={14} />{s.label}{s.needsSymbol ? ` · ${symbol}` : ""}
            </Button>
          ))}
        </div>
        {message && <p className={`text-xs mt-3 ${message.ok ? "text-muted" : "text-critical"}`}>{message.text}</p>}
      </Panel>

      <div className="grid grid-cols-1 2xl:grid-cols-5 gap-4 mb-4">
        <Panel title="Live prices" className="2xl:col-span-3" bodyClass="p-0 overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="border-b border-line">
              <th className="px-4 py-2">Symbol</th><th className="px-2 py-2 text-right">Last</th><th className="px-2 py-2 text-right">Change</th>
              <th className="px-2 py-2 text-right">Volume</th><th className="px-2 py-2 text-right" title="Std. dev. of tick log-returns, last 5 minutes">Volatility</th>
              <th className="px-2 py-2">5 min</th><th className="px-4 py-2">Scenario</th>
            </tr></thead>
            <tbody>
              {(prices ?? []).map((p) => (
                <tr key={p.symbol} onClick={() => setSymbol(p.symbol)}
                  className={`border-b border-line last:border-0 cursor-pointer hover:bg-raised ${p.symbol === symbol ? "bg-raised" : ""}`}>
                  <td className="px-4 py-2"><div className="font-medium">{p.symbol}</div><div className="text-[11px] text-muted">{p.name}</div></td>
                  <td className="px-2 py-2 text-right num">{price(p.last_price)}</td>
                  <td className="px-2 py-2 text-right"><Delta value={p.change_percent} /></td>
                  <td className="px-2 py-2 text-right num text-muted">{num(p.volume)}</td>
                  <td className="px-2 py-2 text-right num text-muted">{p.volatility_percent.toFixed(3)}%</td>
                  <td className="px-2 py-1"><Sparkline points={p.sparkline} /></td>
                  <td className="px-4 py-2 text-xs">{p.scenario === "normal" ? <span className="text-muted">normal</span> :
                    <span className="text-warn inline-flex items-center gap-1"><Activity size={12} />{p.scenario}</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>

        <Panel title={`${symbol} · last 15 minutes`} className="2xl:col-span-2"
          subtitle={selected ? `${price(selected.last_price)} (${pct(selected.change_percent)}) · day range ${price(selected.day_low)} - ${price(selected.day_high)}` : undefined}>
          <div className="h-48">
            <ResponsiveContainer>
              <LineChart data={history ?? []} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid stroke={GRID} vertical={false} />
                <XAxis dataKey="ts" tickFormatter={time} stroke={AXIS} tick={{ fontSize: 11 }} minTickGap={50} />
                <YAxis domain={["auto", "auto"]} stroke={AXIS} tick={{ fontSize: 11 }} width={56} tickFormatter={(v) => price(v)} />
                <Tooltip content={<ChartTooltip format={(v) => price(v)} labelFormat={(l) => time(String(l))} />} />
                <Line type="monotone" dataKey="price" name="Price" stroke={SERIES[0]} strokeWidth={2} dot={false} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <div className="h-24 mt-2">
            <ResponsiveContainer>
              <BarChart data={history ?? []} margin={{ top: 0, right: 8, left: 0, bottom: 0 }}>
                <XAxis dataKey="ts" hide />
                <YAxis stroke={AXIS} tick={{ fontSize: 10 }} width={56} tickFormatter={(v) => `${Math.round(v / 1000)}k`} />
                <Tooltip cursor={{ fill: "rgba(255,255,255,0.04)" }} content={<ChartTooltip format={num} labelFormat={(l) => time(String(l))} />} />
                <Bar dataKey="volume" name="Volume" fill={SERIES[2]} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>
      </div>

      <Panel title="Market anomalies" subtitle="Detected deterministically by the Market Intelligence Agent, interpreted by its ADK run" bodyClass="p-0">
        {anomalies?.length ? (
          <ul>
            {anomalies.map((a) => (
              <li key={a.id} className="px-4 py-3 border-b border-line last:border-0">
                <div className="flex flex-wrap items-center gap-2">
                  <SeverityBadge severity={a.severity} />
                  <span className="font-medium">{a.symbol}</span>
                  <span className="text-xs text-muted">{a.anomaly_type.replace("_", " ")}</span>
                  {a.metrics.price_change_percent != null && <Delta value={a.metrics.price_change_percent as number} />}
                  <span className="ml-auto text-xs text-muted">{dateTime(a.detected_at)}</span>
                </div>
                <p className="text-sm mt-1">{a.description}</p>
                {a.interpretation && <p className="text-sm text-muted mt-1">{a.interpretation}</p>}
                {a.analysis?.likely_drivers?.length ? (
                  <p className="text-xs text-muted mt-1">Likely drivers: {a.analysis.likely_drivers.join(" · ")}</p>
                ) : null}
                <div className="text-[11px] text-faint mt-1">analysis: {a.analysis_source} · <Mono>{a.correlation_id}</Mono></div>
              </li>
            ))}
          </ul>
        ) : <Empty>No anomalies yet. Try a crash or a volume spike above.</Empty>}
      </Panel>
    </>
  );
}
