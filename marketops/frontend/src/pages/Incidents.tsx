import { useState } from "react";
import { Link } from "react-router-dom";
import { ago, humanize } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Empty, ErrorNote, Mono, Panel, SeverityBadge, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import type { Incident } from "../types";

const TABS = [
  { id: "OPEN,INVESTIGATING,AWAITING_APPROVAL", label: "Active" },
  { id: "MITIGATED", label: "Mitigated" },
  { id: "RESOLVED", label: "Resolved" },
  { id: "", label: "All" },
];

export default function Incidents() {
  const [tab, setTab] = useState(TABS[0].id);
  const { data, error } = useResource<Incident[]>(`/api/incidents?limit=200${tab ? `&status=${tab}` : ""}`,
    { onEvents: ["IncidentCreated", "IncidentUpdated", "IncidentMitigated", "IncidentResolved", "IncidentReportGenerated"] });
  return (
    <>
      <PageHeader title="Incident Center" subtitle="Alerts correlated by the Incident Coordinator, with its investigation and recommended actions" />
      <ErrorNote error={error} />
      <Panel bodyClass="p-0" actions={<div className="flex gap-1">{TABS.map((t) => (
        <button key={t.label} onClick={() => setTab(t.id)} className={`text-xs px-2 py-1 rounded ${tab === t.id ? "bg-raised text-ink" : "text-muted hover:text-ink"}`}>{t.label}</button>
      ))}</div>} title="Incidents">
        {data?.length ? (
          <table className="w-full text-sm">
            <thead><tr className="border-b border-line">
              <th className="px-4 py-2">Severity</th><th className="px-2 py-2">Incident</th><th className="px-2 py-2">Status</th>
              <th className="px-2 py-2">Affected</th><th className="px-2 py-2 text-right">Alerts</th>
              <th className="px-2 py-2">Recommendation</th><th className="px-4 py-2 text-right">Opened</th>
            </tr></thead>
            <tbody>
              {data.map((i) => (
                <tr key={i.id} className="border-b border-line last:border-0 hover:bg-raised">
                  <td className="px-4 py-2"><SeverityBadge severity={i.severity} /></td>
                  <td className="px-2 py-2"><Link to={`/incidents/${i.id}`} className="hover:underline font-medium">{i.title}</Link>
                    <div><Mono>{i.id}</Mono> <span className="text-[11px] text-muted">· {humanize(i.category)}</span></div></td>
                  <td className="px-2 py-2"><StatusBadge status={i.status} /></td>
                  <td className="px-2 py-2 text-xs">{i.affected_strategy_id ?? "-"}<div className="text-muted">{i.affected_symbols.join(", ")}</div></td>
                  <td className="px-2 py-2 text-right num">{i.alert_count}</td>
                  <td className="px-2 py-2 text-xs">{i.recommendation ? `${i.recommendation.action_type.replace(/_/g, " ")} ${i.recommendation.target_id}` : <span className="text-muted">monitor</span>}</td>
                  <td className="px-4 py-2 text-right text-xs text-muted">{ago(i.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>No incidents in this view.</Empty>}
      </Panel>
    </>
  );
}
