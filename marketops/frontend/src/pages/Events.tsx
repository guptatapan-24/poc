import { X } from "lucide-react";
import { Fragment, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { time } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Empty, ErrorNote, Json, Mono, Panel, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import type { EventRow } from "../types";

const CONSUMERS = ["market_agent", "risk_agent", "execution_agent", "incident_coordinator", "action_service", "simulator"];

export default function Events() {
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<string | null>(null);
  const filter = {
    event_type: params.get("event_type") ?? "", source: params.get("source") ?? "", consumer: params.get("consumer") ?? "",
    correlation_id: params.get("correlation_id") ?? "", include_ticks: params.get("include_ticks") === "1",
  };
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p); };

  const query = useMemo(() => {
    const q = new URLSearchParams({ limit: "300" });
    if (filter.event_type) q.set("event_type", filter.event_type);
    if (filter.source) q.set("source", filter.source);
    if (filter.consumer) q.set("consumer", filter.consumer);
    if (filter.correlation_id) q.set("correlation_id", filter.correlation_id);
    if (filter.include_ticks) q.set("include_ticks", "true");
    return q.toString();
  }, [filter.event_type, filter.source, filter.consumer, filter.correlation_id, filter.include_ticks]);

  const { data: events, error } = useResource<EventRow[]>(`/api/events?${query}`, { intervalMs: 5000, onEvents: "*" });
  const { data: types } = useResource<{ event_type: string; source: string; count: number }[]>("/api/events/types", { intervalMs: 15000 });
  const eventTypes = [...new Set((types ?? []).map((t) => t.event_type))].sort();
  const sources = [...new Set((types ?? []).map((t) => t.source))].sort();

  const select = "bg-raised border border-line rounded px-2 py-1 text-sm";
  return (
    <>
      <PageHeader title="Event Explorer" subtitle="Every event on the broker, who produced it, which consumers processed it and how" />
      <Panel className="mb-4">
        <div className="flex flex-wrap items-center gap-3">
          <label className="text-xs text-muted">Event type
            <select className={`${select} ml-2`} value={filter.event_type} onChange={(e) => set("event_type", e.target.value)}>
              <option value="">All (except ticks)</option>{eventTypes.map((t) => <option key={t}>{t}</option>)}
            </select></label>
          <label className="text-xs text-muted">Producer
            <select className={`${select} ml-2`} value={filter.source} onChange={(e) => set("source", e.target.value)}>
              <option value="">Any</option>{sources.map((t) => <option key={t}>{t}</option>)}
            </select></label>
          <label className="text-xs text-muted">Consumer
            <select className={`${select} ml-2`} value={filter.consumer} onChange={(e) => set("consumer", e.target.value)}>
              <option value="">Any</option>{CONSUMERS.map((t) => <option key={t}>{t}</option>)}
            </select></label>
          <label className="text-xs text-muted inline-flex items-center gap-1">
            <input type="checkbox" checked={filter.include_ticks} onChange={(e) => set("include_ticks", e.target.checked ? "1" : "")} />Include market ticks</label>
          {filter.correlation_id && (
            <span className="inline-flex items-center gap-1 text-xs bg-accent/15 border border-accent/40 rounded px-2 py-1">
              correlation <Mono className="text-ink">{filter.correlation_id}</Mono>
              <button onClick={() => set("correlation_id", "")} aria-label="Clear correlation filter"><X size={12} /></button>
            </span>
          )}
          <span className="ml-auto text-xs text-muted">{events?.length ?? 0} events · click a correlation id to follow one causal chain</span>
        </div>
      </Panel>
      <ErrorNote error={error} />
      <Panel bodyClass="p-0">
        <div className="overflow-auto max-h-[calc(100vh-15rem)]">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-surface z-10"><tr className="border-b border-line">
              <th className="px-4 py-2">Time</th><th className="px-2 py-2">Event</th><th className="px-2 py-2">Producer</th>
              <th className="px-2 py-2">Consumers · processing status</th><th className="px-2 py-2">Correlation id</th><th className="px-4 py-2">Event id</th>
            </tr></thead>
            <tbody>
              {(events ?? []).map((e) => (
                <Fragment key={e.event_id}>
                  <tr className="border-b border-line hover:bg-raised cursor-pointer" onClick={() => setOpen(open === e.event_id ? null : e.event_id)}>
                    <td className="px-4 py-1.5 text-xs text-muted num whitespace-nowrap">{time(e.ts)}</td>
                    <td className="px-2 py-1.5 whitespace-nowrap">{e.event_type}<div className="text-[10px] text-faint">{e.topic}</div></td>
                    <td className="px-2 py-1.5 text-xs">{e.source}</td>
                    <td className="px-2 py-1.5">
                      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                        {e.consumers.length ? e.consumers.map((c) => (
                          <span key={c.consumer} className="text-xs inline-flex items-center gap-1" title={c.last_error ?? ""}>
                            <span className="text-muted">{c.consumer}</span><StatusBadge status={c.status} />
                            {c.attempts > 1 && <span className="text-warn">x{c.attempts}</span>}
                            {c.duplicates > 0 && <span className="text-accent">+{c.duplicates} dup</span>}
                          </span>
                        )) : <span className="text-xs text-faint">recorded only</span>}
                      </div>
                    </td>
                    <td className="px-2 py-1.5">
                      <button className="font-mono text-[11px] text-accent hover:underline" onClick={(ev) => { ev.stopPropagation(); set("correlation_id", e.correlation_id); }}>
                        {e.correlation_id}</button>
                    </td>
                    <td className="px-4 py-1.5 whitespace-nowrap"><Mono>{e.event_id.slice(0, 16)}</Mono></td>
                  </tr>
                  {open === e.event_id && (
                    <tr className="border-b border-line bg-page"><td colSpan={6} className="p-3">
                      <Json value={{ event_id: e.event_id, event_type: e.event_type, timestamp: e.ts, source: e.source,
                        correlation_id: e.correlation_id, causation_id: e.causation_id, payload: e.payload, processing: e.consumers }} />
                    </td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
          {!events?.length && <Empty>No events match.</Empty>}
        </div>
      </Panel>
    </>
  );
}
