import { ArrowLeft, Bot, CheckCheck, FileSearch, User } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApprovalCard } from "../components/ApprovalCard";
import { dateTime, humanize, time } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Button, Empty, ErrorNote, Mono, Panel, SeverityBadge, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import { api } from "../services/api";
import type { IncidentDetail } from "../types";

const ACTOR_ICON = { human: User, agent: Bot } as Record<string, typeof User>;

export default function IncidentDetailPage() {
  const { id } = useParams();
  const { data: inc, error, reload } = useResource<IncidentDetail>(`/api/incidents/${id}`, { intervalMs: 4000, onEvents: "*" });
  const [msg, setMsg] = useState<string | null>(null);

  async function resolve() {
    try { await api.post(`/api/incidents/${id}/resolve`, { note: "Resolved from the Incident Center" }); reload(); }
    catch (e) { setMsg((e as Error).message); }
  }

  if (!inc) return <><ErrorNote error={error} />{!error && <Empty>Loading...</Empty>}</>;
  const inv = inc.investigation;
  const pending = inc.approvals.filter((a) => a.status === "PENDING");
  return (
    <>
      <Link to="/incidents" className="text-xs text-muted hover:text-ink inline-flex items-center gap-1 mb-2"><ArrowLeft size={12} />Incidents</Link>
      <PageHeader title={inc.title} subtitle={`${inc.id} · ${humanize(inc.category)} · opened ${dateTime(inc.created_at)}`}
        actions={<>
          <SeverityBadge severity={inc.severity} /><StatusBadge status={inc.status} />
          {inc.status !== "RESOLVED" && <Button onClick={resolve} title="Close the incident (risk managers only)"><CheckCheck size={14} />Resolve</Button>}
          <Link to={`/events?correlation_id=${encodeURIComponent(inc.correlation_id)}`} className="text-xs text-accent self-center">Events for this chain</Link>
        </>} />
      {msg && <p className="text-xs text-critical mb-2">{msg}</p>}

      {pending.map((a) => <div key={a.id} className="mb-4"><ApprovalCard approval={{ ...a, incident_title: inc.title, incident_severity: inc.severity }} onDecided={reload} /></div>)}

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div className="xl:col-span-2 space-y-4">
          <Panel title={<span className="inline-flex items-center gap-2"><FileSearch size={15} />Investigation</span>}
            subtitle={inv ? `Written by the Incident Coordinator (${inc.analysis_source}) · confidence ${inv.confidence} · ${dateTime(inv.generated_at)}` : "Pending: investigation starts once alerts settle"}>
            {inv ? (
              <div className="space-y-3 text-sm">
                <p>{inv.summary}</p>
                <div><div className="text-xs text-muted">Root cause</div><p>{inv.root_cause}</p></div>
                <div><div className="text-xs text-muted">Impact</div><p>{inv.impact}</p></div>
                <div><div className="text-xs text-muted">Findings</div>
                  <ul className="list-disc pl-5 space-y-1">{inv.findings.map((f, i) => <li key={i}>{f}</li>)}</ul></div>
                <div><div className="text-xs text-muted">Recommended actions</div>
                  <ul className="list-disc pl-5 space-y-1">{inv.recommended_actions.map((f, i) => <li key={i}>{f}</li>)}</ul></div>
              </div>
            ) : <Empty>No report yet.</Empty>}
          </Panel>

          <Panel title="Correlated alerts" subtitle="Each alert event joins exactly one incident" bodyClass="p-0">
            <table className="w-full text-sm">
              <tbody>
                {inc.alerts.map((a) => (
                  <tr key={a.id} className="border-b border-line last:border-0 align-top">
                    <td className="px-4 py-2 text-xs text-muted num whitespace-nowrap">{time(a.linked_at)}</td>
                    <td className="px-2 py-2"><SeverityBadge severity={a.severity} /></td>
                    <td className="px-2 py-2 text-xs whitespace-nowrap">{humanize(a.alert_kind)}<div className="text-muted">{a.alert_type.replace(/_/g, " ")}</div></td>
                    <td className="px-4 py-2">{a.summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Panel>

          <Panel title="Policy findings" subtitle="Deterministic correlation engine">
            <ul className="list-disc pl-5 text-sm space-y-1">{inc.findings.map((f, i) => <li key={i}>{f}</li>)}</ul>
            {inc.recommendation && <p className="text-sm mt-3"><span className="text-muted">Policy recommendation: </span>
              {inc.recommendation.action_type.replace(/_/g, " ")} <Mono>{inc.recommendation.target_id}</Mono>: {inc.recommendation.rationale}</p>}
          </Panel>

          <Panel title="Approvals and actions" bodyClass="p-0">
            {inc.approvals.length ? (
              <table className="w-full text-sm">
                <tbody>
                  {inc.approvals.map((a) => {
                    const act = inc.actions.find((x) => x.approval_id === a.id);
                    return (
                      <tr key={a.id} className="border-b border-line last:border-0">
                        <td className="px-4 py-2">{a.action_type.replace(/_/g, " ")} <Mono>{a.target_id}</Mono></td>
                        <td className="px-2 py-2"><StatusBadge status={a.status} /></td>
                        <td className="px-2 py-2 text-xs text-muted">{a.reviewer ? `by ${a.reviewer} ${dateTime(a.decided_at)}` : ""}{a.decision_note ? ` · "${a.decision_note}"` : ""}</td>
                        <td className="px-4 py-2 text-xs">{act ? <><StatusBadge status={act.status} /> <span className="text-muted">{JSON.stringify(act.result)}</span></> : ""}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            ) : <Empty>No action requested.</Empty>}
          </Panel>
        </div>

        <div className="space-y-4">
          <Panel title="Audit trail" subtitle="Everything that happened on this causal chain" bodyClass="p-0 max-h-[36rem] overflow-auto">
            <ol>
              {inc.timeline.map((t) => {
                const Icon = ACTOR_ICON[t.actor_type] ?? CheckCheck;
                return (
                  <li key={t.id} className="px-4 py-2 border-b border-line last:border-0 flex gap-2 text-xs">
                    <span className="text-muted num w-16 shrink-0">{time(t.ts)}</span>
                    <Icon size={13} className={`shrink-0 mt-0.5 ${t.actor_type === "human" ? "text-warn" : "text-muted"}`} />
                    <div className="min-w-0"><div className="text-ink">{humanize(t.action)}</div><div className="text-muted truncate">{t.actor} · {t.entity_type} {t.entity_id}</div></div>
                  </li>
                );
              })}
            </ol>
          </Panel>
          <Panel title="Agent runs on this chain" bodyClass="p-0">
            <table className="w-full text-xs">
              <tbody>
                {inc.agent_executions.map((r) => (
                  <tr key={r.id} className="border-b border-line last:border-0">
                    <td className="px-4 py-1.5 text-muted num">{time(r.started_at)}</td>
                    <td className="px-2 py-1.5">{r.agent_id}<div className="text-muted">{r.purpose.replace(/_/g, " ")}</div></td>
                    <td className="px-4 py-1.5"><StatusBadge status={r.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Panel>
        </div>
      </div>
    </>
  );
}
