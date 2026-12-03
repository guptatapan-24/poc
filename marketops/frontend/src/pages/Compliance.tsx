import { Download, Plus, ShieldAlert, Trash2 } from "lucide-react";
import { Fragment, useState } from "react";
import { ApprovalCard, RulesTable } from "../components/ApprovalCard";
import { dateTime, humanize } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Button, Empty, ErrorNote, Mono, Panel, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import { api } from "../services/api";
import type { Approval, ComplianceOverview, ComplianceReview } from "../types";

const EVENTS = ["ComplianceHold", "ComplianceCleared", "ComplianceRejected", "ComplianceAlert", "ApprovalRequested", "ApprovalDecided"];
const CHECKPOINTS = [
  { id: "PRE_ACTIVATION", label: "Before activation", rules: "suitability · mode & registration · parameter bands" },
  { id: "PRE_RELEASE", label: "Before each order release", rules: "pre-trade risk on · kill switches · restricted list · position limits · order rate & type" },
  { id: "POST_EXECUTION", label: "After execution", rules: "surveillance: limit respected · slippage" },
];
const FILTERS = [
  { id: "", label: "Findings" }, { id: "HELD", label: "Held" }, { id: "REJECTED", label: "Rejected" },
  { id: "OVERRIDDEN", label: "Overridden" }, { id: "FLAGGED", label: "Flagged" }, { id: "PASSED", label: "Passed" },
];

export function download(path: string) {
  const a = document.createElement("a");
  a.href = path;
  a.click();
}

export default function Compliance() {
  const { data: o, error, reload } = useResource<ComplianceOverview>("/api/compliance/overview", { intervalMs: 5000, onEvents: EVENTS });
  const [filter, setFilter] = useState("");
  const { data: reviews } = useResource<ComplianceReview[]>(`/api/compliance/reviews?limit=150${filter ? `&status=${filter}` : ""}`, { intervalMs: 4000, onEvents: EVENTS });
  const { data: pending, reload: reloadPending } = useResource<Approval[]>("/api/approvals?status=PENDING", { intervalMs: 3000, onEvents: EVENTS });
  const [open, setOpen] = useState<string | null>(null);
  const [sym, setSym] = useState("");
  const [why, setWhy] = useState("");
  const [msg, setMsg] = useState<string | null>(null);

  async function act(fn: () => Promise<unknown>, ok: string) {
    try { await fn(); setMsg(ok); reload(); } catch (e) { setMsg((e as Error).message); }
  }
  const s = o?.settings;
  const count = (cp: string, st: string) => o?.counts.find((c) => c.checkpoint === cp && c.status === st)?.count ?? 0;
  const signoffs = (pending ?? []).filter((a) => a.kind === "COMPLIANCE_SIGNOFF");
  const band = s && o ? s.profile_bands[o.client_profile.risk_profile] : null;

  return (
    <>
      <PageHeader title="Compliance Center"
        subtitle="Compliance Agent: three checkpoints, one human sign-off. It holds what fails and drafts the decision note; the compliance officer decides." />
      <ErrorNote error={error} />
      {msg && <p className="text-xs text-muted mb-3">{msg}</p>}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mb-4">
        {CHECKPOINTS.map((c) => (
          <div key={c.id} className="bg-surface rounded-lg border border-line px-4 py-3">
            <div className="text-sm font-semibold">{c.label}</div>
            <div className="text-[11px] text-muted mt-0.5">{c.rules}</div>
            <div className="flex gap-4 mt-2 text-xs">
              {c.id === "POST_EXECUTION" ? <span><span className="num text-warn font-semibold">{count(c.id, "FLAGGED")}</span> flagged</span> : <>
                <span><span className="num text-up font-semibold">{count(c.id, "PASSED")}</span> passed</span>
                <span><span className="num text-warn font-semibold">{count(c.id, "HELD")}</span> held</span>
                <span><span className="num text-ink font-semibold">{count(c.id, "OVERRIDDEN")}</span> overridden</span>
                <span><span className="num text-critical font-semibold">{count(c.id, "REJECTED")}</span> rejected</span></>}
            </div>
          </div>
        ))}
      </div>

      {signoffs.length > 0 && (
        <div className="space-y-3 mb-4">
          <h2 className="text-sm font-semibold flex items-center gap-2"><ShieldAlert size={15} className="text-serious" />Awaiting the compliance officer ({signoffs.length})</h2>
          {signoffs.map((a) => <ApprovalCard key={a.id} approval={a} onDecided={() => { reloadPending(); reload(); }} />)}
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4 mb-4">
        <Panel title="Policy" subtitle="Editable by the compliance officer">
          {s && (
            <div className="space-y-2 text-sm">
              <Toggle label="Pre-trade risk checks" value={s.pretrade_risk_enabled} danger="Off: every order is refused (hard rule)"
                onChange={(v) => act(() => api.put("/api/compliance/settings", { pretrade_risk_enabled: v }), "Policy updated")} />
              <Toggle label="LIVE trading gate" value={s.live_trading_allowed} danger="Never on in this POC (paper only)"
                onChange={(v) => act(() => api.put("/api/compliance/settings", { live_trading_allowed: v }), "Policy updated")} />
              <Toggle label="Allow market orders" value={s.allow_market_orders}
                onChange={(v) => act(() => api.put("/api/compliance/settings", { allow_market_orders: v }), "Policy updated")} />
              <div className="flex items-center justify-between"><span className="text-muted">Max orders / minute / strategy</span><span className="num">{s.max_orders_per_minute}</span></div>
              <div className="flex items-center justify-between"><span className="text-muted">Surveillance slippage threshold</span><span className="num">{s.surveillance_slippage_bps} bps</span></div>
              <div className="flex items-center justify-between"><span className="text-muted">Registered algos (LIVE)</span><span>{s.registered_algos.length ? s.registered_algos.join(", ") : "none"}</span></div>
            </div>
          )}
        </Panel>

        <Panel title="Client profile and bands" subtitle="Suitability and parameter bands applied before activation">
          {o && band && (
            <div className="text-sm space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-muted">Risk profile</span>
                <select value={o.client_profile.risk_profile} className="bg-raised border border-line rounded px-2 py-1"
                  onChange={(e) => act(() => api.put("/api/compliance/profile", { risk_profile: e.target.value }), "Client profile updated")}>
                  {Object.keys(s!.profile_bands).map((p) => <option key={p}>{p}</option>)}
                </select>
              </div>
              <div className="flex justify-between"><span className="text-muted">Suitable strategy families</span><span className="text-right">{band.families.map(humanize).join(", ")}</span></div>
              <div className="flex justify-between"><span className="text-muted">Exposure limit</span><span>≤ {band.max_exposure_pct_capital}% of capital</span></div>
              <div className="flex justify-between"><span className="text-muted">Drawdown limit</span><span>≤ {band.max_drawdown_pct}%</span></div>
              <div className="flex justify-between"><span className="text-muted">Concentration limit</span><span>≤ {band.max_concentration_pct}%</span></div>
            </div>
          )}
        </Panel>

        <Panel title="Restricted list" subtitle="Orders in these symbols are held for sign-off">
          <div className="space-y-2">
            {(o?.restricted ?? []).map((r) => (
              <div key={r.symbol} className="flex items-start gap-2 text-sm border-b border-line pb-2 last:border-0">
                <span className="font-semibold w-24">{r.symbol}</span>
                <span className="flex-1 text-xs text-muted">{r.reason}<div>by {r.added_by} · {dateTime(r.created_at)}</div></span>
                <Button variant="ghost" onClick={() => act(() => api.del(`/api/compliance/restricted/${r.symbol}`), `${r.symbol} removed`)}><Trash2 size={13} /></Button>
              </div>
            ))}
            {!o?.restricted.length && <p className="text-xs text-muted">Nothing restricted.</p>}
            <div className="flex gap-2 pt-1">
              <input value={sym} onChange={(e) => setSym(e.target.value.toUpperCase())} placeholder="SYMBOL" className="w-28 bg-raised border border-line rounded px-2 py-1 text-sm" />
              <input value={why} onChange={(e) => setWhy(e.target.value)} placeholder="Reason" className="flex-1 bg-raised border border-line rounded px-2 py-1 text-sm" />
              <Button onClick={() => act(() => api.post("/api/compliance/restricted", { symbol: sym, reason: why || "Restricted by compliance" }), `${sym} restricted`).then(() => { setSym(""); setWhy(""); })}><Plus size={13} />Add</Button>
            </div>
          </div>
        </Panel>
      </div>

      <Panel title="Reviews" bodyClass="p-0" actions={<div className="flex gap-1">{FILTERS.map((f) => (
        <button key={f.label} onClick={() => setFilter(f.id)} className={`text-xs px-2 py-1 rounded ${filter === f.id ? "bg-raised text-ink" : "text-muted hover:text-ink"}`}>{f.label}</button>))}</div>}>
        {reviews?.length ? (
          <div className="overflow-auto max-h-[40rem]">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-surface"><tr className="border-b border-line">
                <th className="px-4 py-2">When</th><th className="px-2 py-2">Checkpoint</th><th className="px-2 py-2">Subject</th>
                <th className="px-2 py-2">Failed rules</th><th className="px-2 py-2">Status</th><th className="px-2 py-2">Decided by</th><th className="px-4 py-2" />
              </tr></thead>
              <tbody>
                {reviews.map((r) => {
                  const failed = r.rule_results.filter((x) => !x.passed);
                  return (
                    <Fragment key={r.id}>
                      <tr className="border-b border-line hover:bg-raised cursor-pointer" onClick={() => setOpen(open === r.id ? null : r.id)}>
                        <td className="px-4 py-2 text-xs text-muted num whitespace-nowrap">{dateTime(r.created_at)}</td>
                        <td className="px-2 py-2 text-xs">{humanize(r.checkpoint)}</td>
                        <td className="px-2 py-2"><Mono className="text-ink">{r.subject_id}</Mono><div className="text-[11px] text-muted">{r.strategy_id} {r.symbol}</div></td>
                        <td className="px-2 py-2 text-xs">{failed.map((x) => x.rule).join(", ") || <span className="text-muted">none</span>}</td>
                        <td className="px-2 py-2"><StatusBadge status={r.status} /></td>
                        <td className="px-2 py-2 text-xs">{r.officer ?? (r.status === "PASSED" ? "rules" : "")}</td>
                        <td className="px-4 py-2 text-right">
                          <Button variant="ghost" title="Download the record pack" onClick={() => download(`/api/compliance/record-pack/review/${r.id}`)}><Download size={13} /></Button>
                        </td>
                      </tr>
                      {open === r.id && (
                        <tr className="border-b border-line bg-page"><td colSpan={7} className="p-4 space-y-3">
                          <RulesTable rules={r.rule_results} />
                          {r.decision_note && (
                            <div className="text-sm space-y-1">
                              <div className="text-xs text-muted">Decision note drafted by the Compliance Agent ({r.analysis_source})</div>
                              <p><span className="text-muted">Facts: </span>{r.decision_note.facts}</p>
                              <p><span className="text-muted">Rule applied: </span>{r.decision_note.rule_applied}</p>
                              <p><span className="text-muted">Suggested outcome: </span><span className="font-semibold">{r.decision_note.suggested_outcome}</span></p>
                              <p><span className="text-muted">Rationale: </span>{r.decision_note.rationale}</p>
                            </div>
                          )}
                          {r.officer && <p className="text-sm"><span className="text-muted">Officer's decision: </span>{r.status} by {r.officer}{r.officer_reason ? `: "${r.officer_reason}"` : ""}</p>}
                        </td></tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : <Empty>No reviews in this view. Add a symbol to the restricted list, or request an activation from the Risk Monitor.</Empty>}
      </Panel>
    </>
  );
}

function Toggle({ label, value, onChange, danger }: { label: string; value: boolean; onChange: (v: boolean) => void; danger?: string }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-muted" title={danger}>{label}</span>
      <button onClick={() => onChange(!value)} className={`text-xs rounded px-2 py-0.5 border ${value ? "border-good/50 text-up" : "border-critical/50 text-critical"}`}>
        {value ? "ON" : "OFF"}
      </button>
    </div>
  );
}

