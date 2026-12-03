import { Lock, Play, RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import { Fragment, useState } from "react";
import { ago, dateTime } from "../components/format";
import { PageHeader } from "../components/Layout";
import { Button, Empty, ErrorNote, Mono, Panel, StatusBadge } from "../components/ui";
import { useResource } from "../hooks/live";
import { api } from "../services/api";
import type { Agent, AgentExecution } from "../types";

function Telemetry({ id }: { id: number }) {
  const { data } = useResource<AgentExecution>(`/api/executions/${id}`, { intervalMs: 60000 });
  if (!data) return <div className="text-xs text-muted p-3">Loading telemetry...</div>;
  return (
    <div className="p-3 space-y-2">
      {data.output && <div className="text-sm"><span className="text-muted text-xs">Final output: </span>{data.output}</div>}
      {data.error && <div className="text-sm text-critical">{data.error}</div>}
      <div className="text-xs text-muted">ADK run <Mono>{data.adk_run_id}</Mono> · status {data.adk_status} {data.stop_reason ? `· ${data.stop_reason}` : ""}</div>
      <table className="w-full text-xs">
        <thead><tr className="border-b border-line"><th className="py-1">#</th><th className="py-1">ADK event</th><th className="py-1">Detail</th></tr></thead>
        <tbody>
          {(data.telemetry ?? []).map((e) => {
            const d = e.data as Record<string, unknown>;
            const denied = e.type === "tool.denied" || (e.type === "authz" && d.allow === false);
            const detail = e.type === "model.call" ? `${d.model} · ${d.input_tokens}→${d.output_tokens} tokens · ${d.latency_ms} ms`
              : e.type.startsWith("tool") ? `${d.tool ?? ""} ${d.status ?? ""} ${d.reason ?? ""} ${d.duration_ms != null ? `${d.duration_ms} ms` : ""}`
              : e.type === "authz" ? `${d.tool} ${d.reason}`
              : e.type.startsWith("approval") ? `${d.tool ?? ""} ${d.decision ?? ""} ${d.by ? `by ${d.by}` : ""}`
              : JSON.stringify(d).slice(0, 140);
            return (
              <tr key={e.seq} className={`border-b border-line last:border-0 ${denied ? "text-critical" : ""}`}>
                <td className="py-1 pr-2 text-muted num">{e.seq}</td>
                <td className="py-1 pr-2 whitespace-nowrap">{denied && <ShieldAlert size={11} className="inline mr-1" />}{e.type}</td>
                <td className="py-1 text-muted break-all">{detail}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default function Agents() {
  const { data: agents, error } = useResource<Agent[]>("/api/agents", { intervalMs: 4000 });
  const [selected, setSelected] = useState<string>("incident_coordinator");
  const { data: runs } = useResource<AgentExecution[]>(`/api/agents/${selected}/executions?limit=40`, { intervalMs: 4000 });
  const [open, setOpen] = useState<number | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const agent = agents?.find((a) => a.id === selected);

  async function command(path: string, label: string) {
    try {
      await api.post(`/api/agents/${selected}/${path}`);
      setNote(`${label} sent to ${selected} over the agent-commands topic. A new execution appears below in a moment.`);
    } catch (e) { setNote((e as Error).message); }
  }

  return (
    <>
      <PageHeader title="Agent Monitor" subtitle="Six ADK agents (each from its own agent.toml) and the deterministic Action Service" />
      <ErrorNote error={error} />
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3 mb-4">
        {(agents ?? []).map((a) => (
          <button key={a.id} onClick={() => { setSelected(a.id); setOpen(null); }}
            className={`text-left bg-surface rounded-lg border p-3 transition-colors ${selected === a.id ? "border-accent" : "border-line hover:border-axis"}`}>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-sm truncate">{a.name}</span>
              <span className="ml-auto"><StatusBadge status={a.health} /></span>
            </div>
            <p className="text-xs text-muted mt-1 line-clamp-2 min-h-[2rem]">{a.description}</p>
            <div className="grid grid-cols-3 gap-1 mt-2 text-xs">
              <div><div className="text-muted">Runs</div><div className="num">{a.kind === "service" ? a.events_processed : a.executions}</div></div>
              <div><div className="text-muted">OK / failed</div><div className="num">{a.succeeded} / <span className={a.failed ? "text-critical" : ""}>{a.failed}</span></div></div>
              <div><div className="text-muted">Avg time</div><div className="num">{a.avg_duration_ms ? `${Math.round(a.avg_duration_ms)} ms` : "-"}</div></div>
            </div>
            <div className="text-[11px] text-muted mt-2">{a.status} · last run {ago(a.last_execution_at)}</div>
          </button>
        ))}
      </div>

      {agent && (
        <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
          <Panel title={agent.name} subtitle={agent.kind === "adk_agent" ? `ADK agent · ${agent.config_path}` : "Deterministic service (not an LLM agent)"}
            actions={agent.kind === "adk_agent" ? <>
              <Button onClick={() => command("run", "Manual run")}><Play size={13} />Run</Button>
              <Button onClick={() => command("governance-probe", "Governance probe")} title="Runs the agent with a scripted model that tries to pause a strategy directly. The ADK must refuse it."><Lock size={13} />Governance probe</Button>
              <Button variant="ghost" onClick={() => command("restart-consumer", "Consumer restart")} title="The agent's Kafka consumer leaves and rejoins its group, resuming from the committed offset"><RefreshCw size={13} /></Button>
            </> : undefined}>
            {note && <p className="text-xs text-muted mb-3">{note}</p>}
            <dl className="text-sm space-y-3">
              <div><dt className="text-xs text-muted">Model</dt><dd>{agent.model}</dd></div>
              <div><dt className="text-xs text-muted">Declared authority (framework §6.4: L0 observe · L1 advise · L2 prepare · L3 act within policy)</dt><dd>{agent.authority}</dd></div>
              <div><dt className="text-xs text-muted mb-1">Permissions (TOML, enforced by the ADK on every tool call)</dt>
                <dd className="flex flex-wrap gap-1">{agent.permissions.map((p) => <span key={p} className="text-xs rounded bg-raised border border-line px-1.5 py-0.5 text-up"><ShieldCheck size={11} className="inline mr-1" />{p}</span>)}</dd></div>
              {agent.denied.length > 0 && <div><dt className="text-xs text-muted mb-1">Denied (deny wins)</dt>
                <dd className="flex flex-wrap gap-1">{agent.denied.map((p) => <span key={p} className="text-xs rounded bg-critical/10 border border-critical/40 px-1.5 py-0.5 text-critical"><Lock size={11} className="inline mr-1" />{p}</span>)}</dd></div>}
              {agent.approvals.length > 0 && <div><dt className="text-xs text-muted">Human approval required for</dt><dd className="text-warn text-sm">{agent.approvals.join(", ")}</dd></div>}
              <div><dt className="text-xs text-muted">Limits</dt><dd className="text-xs">{Object.entries(agent.limits).map(([k, v]) => `${k} ${v}`).join(" · ") || "-"}</dd></div>
              {agent.tools.length > 0 && <div><dt className="text-xs text-muted mb-1">Tools</dt>
                <dd><table className="w-full text-xs"><tbody>{agent.tools.map((t) => {
                  const allowed = (t.requires ?? []).every((r) => agent.permissions.includes(r) && !agent.denied.includes(r));
                  return (
                    <tr key={t.name} className="border-b border-line last:border-0">
                      <td className="py-1 font-mono">{t.name}</td>
                      <td className="py-1 text-muted">{(t.requires ?? []).join(", ")}</td>
                      <td className="py-1 text-right">{allowed ? (t.needs_approval ? <span className="text-warn">approval</span> : <span className="text-up">allowed</span>) : <span className="text-critical">blocked</span>}</td>
                    </tr>);
                })}</tbody></table></dd></div>}
              <div className="text-xs text-muted">Tokens used: {agent.tokens.toLocaleString()} · tool calls: {agent.tool_calls} · denied calls: <span className={agent.denied_tool_calls ? "text-critical" : ""}>{agent.denied_tool_calls}</span></div>
            </dl>
          </Panel>

          <Panel title="Execution history" subtitle="One row per ADK run; open a row for its telemetry" className="xl:col-span-2" bodyClass="p-0">
            {agent.kind === "service" ? <Empty>The Action Service runs no ADK agent; see Approvals and the audit trail.</Empty> :
              runs?.length ? (
                <div className="max-h-[44rem] overflow-auto">
                  <table className="w-full text-sm">
                    <thead className="sticky top-0 bg-surface"><tr className="border-b border-line">
                      <th className="px-4 py-2">Started</th><th className="px-2 py-2">Purpose</th><th className="px-2 py-2">Status</th>
                      <th className="px-2 py-2 text-right">Steps</th><th className="px-2 py-2 text-right">Tools</th>
                      <th className="px-2 py-2 text-right">Denied</th><th className="px-2 py-2 text-right">Tokens</th><th className="px-4 py-2 text-right">Time</th>
                    </tr></thead>
                    <tbody>
                      {runs.map((r) => (
                        <Fragment key={r.id}>
                          <tr onClick={() => setOpen(open === r.id ? null : r.id)} className="border-b border-line cursor-pointer hover:bg-raised">
                            <td className="px-4 py-1.5 text-xs text-muted num">{dateTime(r.started_at)}</td>
                            <td className="px-2 py-1.5">{r.purpose.replace(/_/g, " ")}</td>
                            <td className="px-2 py-1.5"><StatusBadge status={r.status} /></td>
                            <td className="px-2 py-1.5 text-right num">{r.steps}</td>
                            <td className="px-2 py-1.5 text-right num">{r.tool_calls}</td>
                            <td className={`px-2 py-1.5 text-right num ${r.denied_calls ? "text-critical font-semibold" : "text-muted"}`}>{r.denied_calls}</td>
                            <td className="px-2 py-1.5 text-right num text-muted">{r.tokens_in + r.tokens_out}</td>
                            <td className="px-4 py-1.5 text-right num text-muted">{r.duration_ms != null ? `${r.duration_ms} ms` : "..."}</td>
                          </tr>
                          {open === r.id && <tr className="border-b border-line bg-page"><td colSpan={8}><Telemetry id={r.id} /></td></tr>}
                        </Fragment>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <Empty>No runs yet.</Empty>}
          </Panel>
        </div>
      )}
    </>
  );
}
