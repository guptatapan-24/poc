import { Check, ClipboardCheck, Scale, ShieldQuestion, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import type { Approval, PlanTrade, RuleResult } from "../types";
import { ago, dateTime, inr } from "./format";
import { Button, Mono, SeverityBadge, StatusBadge } from "./ui";

const KIND: Record<string, { label: string; Icon: typeof Check; cls: string }> = {
  INCIDENT_ACTION: { label: "Incident action", Icon: ShieldQuestion, cls: "border-warn/40 bg-warn/5" },
  REBALANCE: { label: "Rebalance", Icon: Scale, cls: "border-accent/40 bg-accent/5" },
  COMPLIANCE_SIGNOFF: { label: "Compliance sign-off", Icon: ClipboardCheck, cls: "border-serious/40 bg-serious/5" },
};
const ROLE: Record<string, string> = { risk_manager: "a risk manager / PM", compliance_officer: "the compliance officer" };

export function RulesTable({ rules }: { rules: RuleResult[] }) {
  return (
    <table className="w-full text-xs">
      <thead><tr className="border-b border-line"><th className="py-1 pr-2">Rule</th><th className="py-1 pr-2">Result</th><th className="py-1 pr-2">Detail</th><th className="py-1">Basis</th></tr></thead>
      <tbody>{rules.map((r) => (
        <tr key={r.rule} className="border-b border-line last:border-0 align-top">
          <td className="py-1 pr-2 font-mono whitespace-nowrap">{r.rule}</td>
          <td className={`py-1 pr-2 whitespace-nowrap font-semibold ${r.passed ? "text-up" : r.severity === "HARD" ? "text-critical" : "text-warn"}`}>
            {r.passed ? "pass" : r.severity === "HARD" ? "fail (hard)" : r.severity === "FLAG" ? "flag" : "fail (soft)"}</td>
          <td className="py-1 pr-2">{r.detail}</td>
          <td className="py-1 text-muted">{r.basis}</td>
        </tr>))}</tbody>
    </table>
  );
}

export function TradesTable({ trades }: { trades: PlanTrade[] }) {
  return (
    <table className="w-full text-xs">
      <thead><tr className="border-b border-line"><th className="py-1">Side</th><th className="py-1">Symbol</th><th className="py-1 text-right">Qty</th><th className="py-1 text-right">Notional</th><th className="py-1 pl-3">Why</th></tr></thead>
      <tbody>{trades.map((t) => (
        <tr key={t.side + t.symbol} className="border-b border-line last:border-0">
          <td className={`py-1 font-semibold ${t.side === "BUY" ? "text-accent" : "text-serious"}`}>{t.side}</td>
          <td className="py-1">{t.symbol}</td>
          <td className="py-1 text-right num">{t.quantity}</td>
          <td className="py-1 text-right num">{inr(t.notional)}</td>
          <td className="py-1 pl-3 text-muted">{t.reason}{t.detail ? `: ${t.detail}` : ""}</td>
        </tr>))}</tbody>
    </table>
  );
}

/** A pending approval of any kind. The backend checks the reviewer's role; the requesting agent's ADK run resumes. */
export function ApprovalCard({ approval, onDecided }: { approval: Approval; onDecided?: () => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const k = KIND[approval.kind] ?? KIND.INCIDENT_ACTION;
  const d = approval.details || {};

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

  const signoff = approval.kind === "COMPLIANCE_SIGNOFF";
  return (
    <div className={`rounded-lg border p-4 ${k.cls}`}>
      <div className="flex flex-wrap items-center gap-2">
        <k.Icon size={16} className="text-warn" />
        <span className="text-[11px] uppercase tracking-wide text-muted">{k.label}</span>
        <span className="font-semibold">{approval.action_type.replace(/_/g, " ")}</span>
        <Mono className="text-ink">{approval.target_id}</Mono>
        <StatusBadge status={approval.status} />
        <span className="ml-auto text-xs text-muted">requested {ago(approval.requested_at)} · expires {dateTime(approval.expires_at)}</span>
      </div>
      {approval.incident_title && (
        <div className="mt-2 text-sm flex items-center gap-2">
          {approval.incident_severity && <SeverityBadge severity={approval.incident_severity} />}
          <Link to={`/incidents/${approval.incident_id}`} className="hover:underline">{approval.incident_title}</Link>
        </div>
      )}
      <dl className="mt-3 grid gap-2 text-sm">
        <div><dt className="text-xs text-muted">Requested by</dt><dd>{approval.requesting_agent} <span className="text-xs text-muted">(ADK run <Mono>{approval.adk_run_id?.slice(0, 12)}</Mono> is paused on this request) · decided by <span className="text-ink">{ROLE[approval.required_role] ?? approval.required_role}</span></span></dd></div>
        <div><dt className="text-xs text-muted">{signoff ? "Drafted rationale" : "Reason"}</dt><dd>{approval.reason}</dd></div>
        {signoff && d.decision_note?.suggested_outcome && (
          <div><dt className="text-xs text-muted">Agent's suggested outcome</dt><dd className="font-semibold">{String(d.decision_note.suggested_outcome).replace(/_/g, " ")}</dd></div>)}
        {signoff && d.failed_rules?.length > 0 && <div><dt className="text-xs text-muted mb-1">Failed rules ({String(d.checkpoint).replace(/_/g, " ").toLowerCase()})</dt><dd><RulesTable rules={d.failed_rules} /></dd></div>}
        {approval.kind === "REBALANCE" && d.trades && (
          <div><dt className="text-xs text-muted mb-1">Trades (sells first; buys after sells reach a 0.95 fill ratio) · turnover {d.metrics?.turnover_pct}% · est. cost {inr(d.metrics?.est_cost)}</dt>
            <dd><TradesTable trades={d.trades} /></dd></div>)}
        {!signoff && <div><dt className="text-xs text-muted">Risk assessment</dt><dd className="text-muted">{approval.risk_assessment}</dd></div>}
      </dl>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder={signoff ? "Reason for the decision (recorded)" : "Note for the audit trail (optional)"}
          className="flex-1 min-w-[12rem] bg-raised border border-line rounded px-2 py-1.5 text-sm" />
        <Button variant="primary" busy={busy === "approve"} disabled={!!busy} onClick={() => decide("approve")}><Check size={14} />{signoff ? "Sign off (override)" : "Approve"}</Button>
        <Button variant="danger" busy={busy === "reject"} disabled={!!busy} onClick={() => decide("reject")}><X size={14} />Reject</Button>
      </div>
      {error && <p className="text-xs text-critical mt-2">{error}</p>}
    </div>
  );
}
