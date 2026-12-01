import { Check, ShieldQuestion, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import type { Approval } from "../types";
import { ago, dateTime } from "./format";
import { Button, Mono, SeverityBadge, StatusBadge } from "./ui";

/** A pending approval. Deciding goes to the backend, which checks the reviewer's role; the ADK run resumes from there. */
export function ApprovalCard({ approval, onDecided }: { approval: Approval; onDecided?: () => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function decide(decision: "approve" | "reject") {
    setBusy(decision);
    setError(null);
    try {
      await api.post(`/api/approvals/${approval.id}/${decision}`, { note: note || null });
      onDecided?.();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="rounded-lg border border-warn/40 bg-warn/5 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <ShieldQuestion size={16} className="text-warn" />
        <span className="font-semibold">{approval.action_type.replace(/_/g, " ")}</span>
        <Mono className="text-ink">{approval.target_id}</Mono>
        <StatusBadge status={approval.status} />
        <span className="ml-auto text-xs text-muted">requested {ago(approval.requested_at)} · expires {dateTime(approval.expires_at)}</span>
      </div>
      {approval.incident_title && (
        <div className="mt-2 text-sm flex items-center gap-2">
          {approval.incident_severity && <SeverityBadge severity={approval.incident_severity} />}
          <Link to={`/incidents/${approval.incident_id}`} className="hover:underline">{approval.incident_title}</Link>
          <Mono>{approval.incident_id}</Mono>
        </div>
      )}
      <dl className="mt-3 grid gap-2 text-sm">
        <div><dt className="text-xs text-muted">Requested by</dt><dd>{approval.requesting_agent} <span className="text-xs text-muted">(ADK run <Mono>{approval.adk_run_id?.slice(0, 12)}</Mono> is paused on this request)</span></dd></div>
        <div><dt className="text-xs text-muted">Reason</dt><dd>{approval.reason}</dd></div>
        <div><dt className="text-xs text-muted">Risk assessment</dt><dd className="text-muted">{approval.risk_assessment}</dd></div>
        <div><dt className="text-xs text-muted">Exact action</dt><dd><Mono>{JSON.stringify(approval.action_params)}</Mono></dd></div>
      </dl>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note for the audit trail (optional)"
          className="flex-1 min-w-[12rem] bg-raised border border-line rounded px-2 py-1.5 text-sm" />
        <Button variant="primary" busy={busy === "approve"} disabled={!!busy} onClick={() => decide("approve")}><Check size={14} />Approve</Button>
        <Button variant="danger" busy={busy === "reject"} disabled={!!busy} onClick={() => decide("reject")}><X size={14} />Reject</Button>
      </div>
      {error && <p className="text-xs text-critical mt-2">{error}</p>}
    </div>
  );
}
