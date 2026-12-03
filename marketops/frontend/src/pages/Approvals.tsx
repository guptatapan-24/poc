import { ApprovalCard } from "../components/ApprovalCard";
import { dateTime } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Empty, ErrorNote, Mono, Panel, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import type { Action, Approval } from "../types";

const EVENTS = ["ApprovalRequested", "ApprovalDecided", "ActionApproved", "ActionExecuted", "ActionFailed"];

export default function Approvals() {
  const { data: pending, error, reload } = useResource<Approval[]>("/api/approvals?status=PENDING", { intervalMs: 3000, onEvents: EVENTS });
  const { data: history } = useResource<Approval[]>("/api/approvals?status=APPROVED,REJECTED,EXPIRED&limit=100", { onEvents: EVENTS });
  const { data: actions } = useResource<Action[]>("/api/actions?limit=100", { onEvents: EVENTS });
  return (
    <>
      <PageHeader title="Approval Center" subtitle="Everything that needs a person: incident actions and rebalances (risk manager / PM), compliance sign-offs (compliance officer). Agents only ask; the Action Service re-validates before executing." />
      <ErrorNote error={error} />
      <div className="space-y-3 mb-6">
        {pending?.length ? pending.map((a) => <ApprovalCard key={a.id} approval={a} onDecided={reload} />)
          : <Panel><Empty>No pending approvals.</Empty></Panel>}
      </div>
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <Panel title="Decision history" bodyClass="p-0 overflow-x-auto">
          {history?.length ? (
            <table className="w-full text-sm">
              <thead><tr className="border-b border-line"><th className="px-4 py-2">Action</th><th className="px-2 py-2">Decision</th><th className="px-2 py-2">Reviewer</th><th className="px-4 py-2">Decided</th></tr></thead>
              <tbody>{history.map((a) => (
                <tr key={a.id} className="border-b border-line last:border-0">
                  <td className="px-4 py-2">{a.action_type.replace(/_/g, " ")} <Mono>{a.target_id}</Mono><div className="text-xs text-muted truncate max-w-xs">{a.incident_title ?? a.kind.replace(/_/g, " ").toLowerCase()}</div></td>
                  <td className="px-2 py-2"><StatusBadge status={a.status} /></td>
                  <td className="px-2 py-2 text-sm">{a.reviewer ?? "system"}{a.decision_note && <div className="text-xs text-muted">"{a.decision_note}"</div>}</td>
                  <td className="px-4 py-2 text-xs text-muted">{dateTime(a.decided_at)}</td>
                </tr>))}</tbody>
            </table>
          ) : <Empty>No decisions yet.</Empty>}
        </Panel>
        <Panel title="Executed actions" subtitle="Action Service results" bodyClass="p-0 overflow-x-auto">
          {actions?.length ? (
            <table className="w-full text-sm">
              <thead><tr className="border-b border-line"><th className="px-4 py-2">Action</th><th className="px-2 py-2">Status</th><th className="px-2 py-2">Result</th><th className="px-4 py-2">Executed</th></tr></thead>
              <tbody>{actions.map((a) => (
                <tr key={a.id} className="border-b border-line last:border-0">
                  <td className="px-4 py-2">{a.action_type.replace(/_/g, " ")}<div><Mono>{a.id}</Mono></div></td>
                  <td className="px-2 py-2"><StatusBadge status={a.status} /><div className="text-xs text-muted">approved by {a.approved_by}</div></td>
                  <td className="px-2 py-2 text-xs text-muted break-all">{JSON.stringify(a.result)}</td>
                  <td className="px-4 py-2 text-xs text-muted">{dateTime(a.executed_at)}<div>{a.executed_by}</div></td>
                </tr>))}</tbody>
            </table>
          ) : <Empty>No actions executed yet.</Empty>}
        </Panel>
      </div>
    </>
  );
}
