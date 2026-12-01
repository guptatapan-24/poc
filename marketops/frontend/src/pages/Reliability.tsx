import { Bomb, Copy, FlaskConical, RotateCcw, ShieldAlert } from "lucide-react";
import { useState } from "react";
import { dateTime } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Button, Empty, ErrorNote, Mono, Panel, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import { api } from "../services/api";
import type { AuditEntry, EventRow } from "../types";

interface ConsumerStats { consumer: string; by_status: Record<string, number>; attempts: number; retries: number; duplicates: number; avg_latency_ms: number | null }
interface DeadLetter { id: number; event_id: string; consumer: string; topic: string; event_type: string; error: string; attempts: number; created_at: string; replayed_at: string | null }
interface Fault { id: number; consumer: string; event_type: string | null; remaining: number; note: string; created_at: string }

const CONSUMERS = ["incident_coordinator", "risk_agent", "market_agent", "execution_agent", "action_service", "simulator"];

export default function Reliability() {
  const { data: consumers, error } = useResource<ConsumerStats[]>("/api/system/consumers", { intervalMs: 3000 });
  const { data: dlq, reload: reloadDlq } = useResource<DeadLetter[]>("/api/events/dead-letters", { onEvents: ["DeadLetter"] });
  const { data: faults, reload: reloadFaults } = useResource<Fault[]>("/api/system/faults", { intervalMs: 3000 });
  const { data: denied } = useResource<AuditEntry[]>("/api/audit?action=TOOL_CALL_DENIED&limit=20", { intervalMs: 5000 });
  const [consumer, setConsumer] = useState(CONSUMERS[0]);
  const [count, setCount] = useState(1);
  const [log, setLog] = useState<string[]>([]);
  const say = (s: string) => setLog((l) => [`${new Date().toLocaleTimeString("en-GB")}  ${s}`, ...l].slice(0, 12));

  async function run(label: string, fn: () => Promise<unknown>) {
    try { const r = await fn(); say(`${label}: ${JSON.stringify(r)}`); } catch (e) { say(`${label} failed: ${(e as Error).message}`); }
  }

  const duplicate = () => run("Duplicate", async () => {
    const [last] = await api.get<EventRow[]>("/api/events?event_type=RiskAlert,MarketAnomalyDetected&limit=1");
    if (!last) throw new Error("no alert event yet: trigger a crash first");
    return api.post("/api/system/duplicate", { event_id: last.event_id });
  });

  return (
    <>
      <PageHeader title="Reliability Lab" subtitle="Demonstrate retries, idempotency, the dead-letter queue, consumer restarts and governance refusals" />
      <ErrorNote error={error} />
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4 mb-4">
        <Panel title={<span className="inline-flex items-center gap-2"><FlaskConical size={15} />Inject failures</span>}
          subtitle="The next N handling attempts of a consumer fail. Fewer than 3: the retry succeeds. 3 or more: the event is dead-lettered.">
          <div className="space-y-3 text-sm">
            <label className="block text-xs text-muted">Consumer
              <select value={consumer} onChange={(e) => setConsumer(e.target.value)} className="block w-full mt-1 bg-raised border border-line rounded px-2 py-1.5 text-sm text-ink">
                {CONSUMERS.map((c) => <option key={c}>{c}</option>)}
              </select></label>
            <label className="block text-xs text-muted">Failures
              <input type="number" min={1} max={20} value={count} onChange={(e) => setCount(Number(e.target.value))}
                className="block w-full mt-1 bg-raised border border-line rounded px-2 py-1.5 text-sm text-ink" /></label>
            <div className="flex flex-wrap gap-2">
              <Button variant="primary" onClick={() => run("Fault injected", () => api.post("/api/system/faults", { consumer, count })).then(reloadFaults)}>Inject</Button>
              <Button onClick={() => run("Faults cleared", () => api.del("/api/system/faults")).then(reloadFaults)}>Clear all</Button>
            </div>
            <p className="text-xs text-muted">Active switches: {(faults ?? []).filter((f) => f.remaining > 0).map((f) => `${f.consumer} x${f.remaining}`).join(", ") || "none"}.
              The incident coordinator only handles events during incidents: trigger a crash after injecting.</p>
          </div>
        </Panel>

        <Panel title={<span className="inline-flex items-center gap-2"><Bomb size={15} />Bad and duplicate events</span>} subtitle="Consumers must neither crash nor block nor act twice">
          <div className="flex flex-col gap-2 items-start">
            <Button onClick={() => run("Malformed message", () => api.post("/api/system/poison", { topic: "risk-alerts", kind: "malformed" })).then(reloadDlq)}><Bomb size={14} />Publish malformed bytes to risk-alerts</Button>
            <Button onClick={() => run("Invalid payload", () => api.post("/api/system/poison", { topic: "risk-alerts", kind: "invalid_payload" })).then(reloadDlq)}><Bomb size={14} />Publish a RiskAlert with an invalid payload</Button>
            <Button onClick={duplicate}><Copy size={14} />Re-publish the latest alert with the same event id</Button>
            <p className="text-xs text-muted">Malformed and invalid events go straight to the dead-letter queue (no point retrying). Duplicates show as "+1 dup" in the Event Explorer and change nothing.</p>
          </div>
        </Panel>

        <Panel title="Activity" bodyClass="p-3">
          {log.length ? <ul className="text-[11px] font-mono text-muted space-y-1 break-all">{log.map((l, i) => <li key={i}>{l}</li>)}</ul> : <Empty>Results of your actions appear here.</Empty>}
        </Panel>
      </div>

      <Panel title="Consumers" subtitle="Per consumer group: processing outcomes, retries, duplicates skipped, latency" className="mb-4" bodyClass="p-0 overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr className="border-b border-line">
            <th className="px-4 py-2">Consumer</th><th className="px-2 py-2 text-right">Processed</th><th className="px-2 py-2 text-right">Retries</th>
            <th className="px-2 py-2 text-right">Duplicates skipped</th><th className="px-2 py-2 text-right">Dead-lettered</th>
            <th className="px-2 py-2 text-right">In flight / failed</th><th className="px-4 py-2 text-right">Avg latency</th>
          </tr></thead>
          <tbody>
            {(consumers ?? []).map((c) => (
              <tr key={c.consumer} className="border-b border-line last:border-0">
                <td className="px-4 py-2">{c.consumer}</td>
                <td className="px-2 py-2 text-right num">{c.by_status.PROCESSED ?? 0}</td>
                <td className={`px-2 py-2 text-right num ${c.retries ? "text-warn" : "text-muted"}`}>{c.retries}</td>
                <td className={`px-2 py-2 text-right num ${c.duplicates ? "text-accent" : "text-muted"}`}>{c.duplicates}</td>
                <td className={`px-2 py-2 text-right num ${c.by_status.DEAD_LETTERED ? "text-critical font-semibold" : "text-muted"}`}>{c.by_status.DEAD_LETTERED ?? 0}</td>
                <td className="px-2 py-2 text-right num text-muted">{(c.by_status.PROCESSING ?? 0) + (c.by_status.FAILED ?? 0)}</td>
                <td className="px-4 py-2 text-right num text-muted">{c.avg_latency_ms != null ? `${c.avg_latency_ms} ms` : "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <Panel title="Dead-letter queue" subtitle="Events a consumer could not process; replay lets only that consumer try again" bodyClass="p-0 max-h-[30rem] overflow-auto">
          {dlq?.length ? (
            <ul>{dlq.map((d) => (
              <li key={d.id} className="px-4 py-3 border-b border-line last:border-0">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-medium">{d.event_type}</span><span className="text-xs text-muted">on {d.topic} · consumer {d.consumer} · {d.attempts} attempt(s)</span>
                  <span className="ml-auto text-xs text-muted">{dateTime(d.created_at)}</span>
                </div>
                <p className="text-xs text-critical mt-1 break-all">{d.error}</p>
                <div className="flex items-center gap-2 mt-1">
                  <Mono>{d.event_id}</Mono>
                  {d.replayed_at ? <StatusBadge status="RESUMED" /> :
                    <Button variant="ghost" onClick={() => run("Replay", () => api.post(`/api/events/dead-letters/${d.id}/replay`)).then(reloadDlq)}><RotateCcw size={12} />Replay</Button>}
                </div>
              </li>))}</ul>
          ) : <Empty>The dead-letter queue is empty.</Empty>}
        </Panel>
        <Panel title={<span className="inline-flex items-center gap-2"><ShieldAlert size={15} />Refused tool calls</span>}
          subtitle="Agents trying something their permissions do not allow (run a governance probe from the Agent Monitor)" bodyClass="p-0 max-h-[30rem] overflow-auto">
          {denied?.length ? (
            <table className="w-full text-sm"><tbody>{denied.map((d) => (
              <tr key={d.id} className="border-b border-line last:border-0">
                <td className="px-4 py-2 text-xs text-muted">{dateTime(d.ts)}</td>
                <td className="px-2 py-2">{d.actor}</td>
                <td className="px-2 py-2 font-mono text-xs">{String(d.details.tool)}</td>
                <td className="px-4 py-2 text-xs text-critical">{String(d.details.reason)}</td>
              </tr>))}</tbody></table>
          ) : <Empty>No refusals recorded.</Empty>}
        </Panel>
      </div>
    </>
  );
}
