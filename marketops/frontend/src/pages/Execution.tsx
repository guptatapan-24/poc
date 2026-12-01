import { useState } from "react";
import { dateTime, price, time } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Empty, ErrorNote, Mono, Panel, SeverityBadge, Stat, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import type { ExecutionAlert, Order } from "../types";

const FILTERS = [
  { id: "", label: "All" },
  { id: "NEW,PENDING,PARTIALLY_FILLED", label: "Working" },
  { id: "PARTIALLY_FILLED", label: "Partially filled" },
  { id: "FILLED", label: "Filled" },
  { id: "REJECTED", label: "Rejected" },
  { id: "CANCELLED", label: "Cancelled" },
];

export default function Execution() {
  const [filter, setFilter] = useState("");
  const { data: orders, error } = useResource<Order[]>(`/api/orders?limit=200${filter ? `&status=${filter}` : ""}`, { intervalMs: 2000 });
  const { data: summary } = useResource<{ by_status: Record<string, number>; working_orders: number; rejection_rate_percent: number }>("/api/execution/summary", { intervalMs: 3000 });
  const { data: alerts } = useResource<ExecutionAlert[]>("/api/execution/alerts?limit=50", { onEvents: ["OrderExecutionDelayed", "ExecutionAlert"] });

  return (
    <>
      <PageHeader title="Execution Monitor" subtitle="Simulated order lifecycle, watched by the Execution Monitoring Agent" />
      <ErrorNote error={error} />
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3 mb-4">
        <Stat label="Working orders" value={summary?.working_orders ?? "-"} />
        <Stat label="Filled (5 min)" value={summary?.by_status.FILLED ?? 0} />
        <Stat label="Partially filled (5 min)" value={summary?.by_status.PARTIALLY_FILLED ?? 0} />
        <Stat label="Rejected (5 min)" value={summary?.by_status.REJECTED ?? 0} tone={summary?.by_status.REJECTED ? "warn" : undefined} />
        <Stat label="Rejection rate (5 min)" value={summary ? `${summary.rejection_rate_percent}%` : "-"} tone={(summary?.rejection_rate_percent ?? 0) > 20 ? "bad" : undefined} />
      </div>

      <div className="grid grid-cols-1 2xl:grid-cols-3 gap-4">
        <Panel title="Orders" className="2xl:col-span-2" bodyClass="p-0"
          actions={<div className="flex gap-1">{FILTERS.map((f) => (
            <button key={f.id} onClick={() => setFilter(f.id)}
              className={`text-xs px-2 py-1 rounded ${filter === f.id ? "bg-raised text-ink" : "text-muted hover:text-ink"}`}>{f.label}</button>
          ))}</div>}>
          <div className="overflow-auto max-h-[40rem]">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-surface"><tr className="border-b border-line">
                <th className="px-4 py-2">Order</th><th className="px-2 py-2">Symbol</th><th className="px-2 py-2">Strategy</th>
                <th className="px-2 py-2">Side</th><th className="px-2 py-2 text-right">Qty</th><th className="px-2 py-2 text-right">Filled</th>
                <th className="px-2 py-2 text-right">Pending</th><th className="px-2 py-2 text-right">Limit</th>
                <th className="px-2 py-2">Status</th><th className="px-2 py-2 text-right">Delay</th><th className="px-4 py-2">Submitted</th>
              </tr></thead>
              <tbody>
                {(orders ?? []).map((o) => {
                  const slow = (o.age_seconds ?? 0) > 45;
                  return (
                    <tr key={o.id} className="border-b border-line last:border-0">
                      <td className="px-4 py-1.5"><Mono>{o.id}</Mono></td>
                      <td className="px-2 py-1.5">{o.symbol}</td>
                      <td className="px-2 py-1.5 text-xs text-muted">{o.strategy_id}</td>
                      <td className={`px-2 py-1.5 text-xs font-semibold ${o.side === "BUY" ? "text-accent" : "text-serious"}`}>{o.side}</td>
                      <td className="px-2 py-1.5 text-right num">{o.quantity}</td>
                      <td className="px-2 py-1.5 text-right num">{o.filled_quantity}</td>
                      <td className="px-2 py-1.5 text-right num">{o.pending_quantity || ""}</td>
                      <td className="px-2 py-1.5 text-right num text-muted">{price(o.limit_price)}</td>
                      <td className="px-2 py-1.5"><StatusBadge status={o.status} />{o.reject_reason && <div className="text-[10px] text-muted">{o.reject_reason}</div>}</td>
                      <td className={`px-2 py-1.5 text-right num ${slow ? "text-warn font-semibold" : "text-muted"}`}>{o.age_seconds != null ? `${Math.round(o.age_seconds)}s` : ""}</td>
                      <td className="px-4 py-1.5 text-xs text-muted num">{time(o.submitted_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {!orders?.length && <Empty>No orders match.</Empty>}
          </div>
        </Panel>

        <Panel title="Execution alerts" subtitle="Delays, stalled partial fills, gateway degradation, fill discrepancies" bodyClass="p-0 max-h-[44rem] overflow-auto">
          {alerts?.length ? (
            <ul>
              {alerts.map((a) => (
                <li key={a.id} className="px-4 py-3 border-b border-line last:border-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <SeverityBadge severity={a.severity} />
                    <span className="text-sm font-medium">{a.alert_type.replace(/_/g, " ")}</span>
                    <span className="ml-auto text-xs text-muted">{dateTime(a.created_at)}</span>
                  </div>
                  <p className="text-sm mt-1">{a.description}</p>
                  {a.assessment?.assessment && <p className="text-xs text-muted mt-1">{a.assessment.assessment}</p>}
                </li>
              ))}
            </ul>
          ) : <Empty>No execution problems detected. Try "Gateway failure" on the Market Monitor.</Empty>}
        </Panel>
      </div>
    </>
  );
}
