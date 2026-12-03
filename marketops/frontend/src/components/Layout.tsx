import { Activity, Bot, CandlestickChart, ClipboardCheck, FileCheck2, Gauge, LayoutDashboard, ListTree, Scale, ShieldCheck, Siren, Wrench } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { useLive, useResource } from "../hooks/live";
import { currentUser, setCurrentUser } from "../services/api";
import type { Overview, User } from "../types";

const NAV = [
  { to: "/", label: "Overview", Icon: LayoutDashboard },
  { to: "/market", label: "Market Monitor", Icon: CandlestickChart },
  { to: "/risk", label: "Risk Monitor", Icon: Gauge },
  { to: "/execution", label: "Execution Monitor", Icon: Activity },
  { to: "/agents", label: "Agent Monitor", Icon: Bot },
  { to: "/events", label: "Event Explorer", Icon: ListTree },
  { to: "/incidents", label: "Incident Center", Icon: Siren },
  { to: "/approvals", label: "Approval Center", Icon: ClipboardCheck },
  { to: "/compliance", label: "Compliance Center", Icon: FileCheck2 },
  { to: "/rebalancer", label: "Portfolio Rebalancer", Icon: Scale },
  { to: "/reliability", label: "Reliability Lab", Icon: Wrench },
];

export function Layout({ children }: { children: ReactNode }) {
  const { connected } = useLive();
  const { data: o } = useResource<Overview>("/api/dashboard/overview", { intervalMs: 5000, onEvents: ["ApprovalRequested", "ApprovalDecided", "IncidentCreated", "IncidentMitigated"] });
  const { data: users } = useResource<User[]>("/api/users", { intervalMs: 600000 });
  const [user, setUser] = useState(currentUser());
  useEffect(() => setCurrentUser(user), [user]);
  const role = users?.find((u) => u.username === user)?.role;

  return (
    <div className="min-h-screen flex">
      <aside className="w-56 shrink-0 bg-surface border-r border-line hidden md:flex flex-col">
        <div className="px-4 py-4 flex items-center gap-2 border-b border-line">
          <ShieldCheck className="text-accent" size={22} />
          <div>
            <div className="font-semibold leading-tight">MarketOps</div>
            <div className="text-[11px] text-muted">Trading ops intelligence</div>
          </div>
        </div>
        <nav className="flex-1 py-2">
          {NAV.map(({ to, label, Icon }) => (
            <NavLink key={to} to={to} end={to === "/"}
              className={({ isActive }) => `flex items-center gap-2.5 px-4 py-2 text-sm ${isActive ? "text-ink bg-raised border-l-2 border-accent" : "text-muted hover:text-ink border-l-2 border-transparent"}`}>
              <Icon size={16} />{label}
              {to === "/approvals" && !!o?.pending_approvals && (
                <span className="ml-auto rounded bg-warn text-page text-[10px] font-bold px-1.5">{o.pending_approvals}</span>
              )}
            </NavLink>
          ))}
        </nav>
        <div className="p-4 text-[11px] text-muted border-t border-line leading-relaxed">
          Paper trading only. All prices, orders and positions are <span className="text-warn font-semibold">SIMULATED</span>.
        </div>
      </aside>

      <div className="flex-1 min-w-0 flex flex-col">
        <header className="h-12 bg-surface border-b border-line flex items-center gap-4 px-4 text-xs">
          <span className="rounded border border-warn/50 text-warn px-1.5 py-0.5 font-semibold tracking-wide">SIMULATED</span>
          <Indicator ok={!!o?.simulator.live} label={o?.simulator.live ? "Market feed live" : "Market feed stopped"} />
          <Indicator ok={connected} label={connected ? "Event stream" : "Event stream offline"} />
          {o && <span className="text-muted hidden lg:inline">Agent model: <span className="text-ink">{o.llm_mode === "live" ? "LLM" : "offline policy (no LLM)"}</span></span>}
          <div className="ml-auto flex items-center gap-2">
            <label htmlFor="user" className="text-muted">Acting as</label>
            <select id="user" value={user} onChange={(e) => setUser(e.target.value)}
              className="bg-raised border border-line rounded px-2 py-1 text-ink">
              {(users ?? [{ username: user, display_name: user, role: "", id: 0 }]).map((u) => (
                <option key={u.username} value={u.username}>{u.display_name}</option>
              ))}
            </select>
            {role && <span className="text-muted">({role === "risk_manager" ? "approves trades and rebalances" : role === "compliance_officer" ? "signs off compliance holds" : "read only"})</span>}
          </div>
        </header>
        <nav className="md:hidden flex overflow-x-auto border-b border-line bg-surface">
          {NAV.map(({ to, label }) => (
            <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => `px-3 py-2 text-xs whitespace-nowrap ${isActive ? "text-ink border-b-2 border-accent" : "text-muted"}`}>{label}</NavLink>
          ))}
        </nav>
        <main className="flex-1 p-4 lg:p-6 overflow-x-hidden">{children}</main>
      </div>
    </div>
  );
}

function Indicator({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-muted">
      <span className={`w-2 h-2 rounded-full ${ok ? "bg-good" : "bg-critical"}`} aria-hidden />{label}
    </span>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3 mb-4">
      <div>
        <h1 className="text-xl font-semibold">{title}</h1>
        {subtitle && <p className="text-sm text-muted mt-0.5">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}
