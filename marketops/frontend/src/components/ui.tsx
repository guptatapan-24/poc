import { AlertOctagon, AlertTriangle, CheckCircle2, Circle, Info, Loader2, ShieldAlert } from "lucide-react";
import type { ReactNode } from "react";
import type { Severity } from "../types";
import { pct } from "./format";

export function Panel({ title, subtitle, actions, children, className = "", bodyClass = "p-4" }:
  { title?: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; bodyClass?: string }) {
  return (
    <section className={`bg-surface rounded-lg border border-line min-w-0 ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 px-4 pt-3 pb-2 border-b border-line">
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-ink truncate">{title}</h2>
            {subtitle && <p className="text-xs text-muted mt-0.5">{subtitle}</p>}
          </div>
          {actions && <div className="flex items-center gap-2 shrink-0">{actions}</div>}
        </header>
      )}
      <div className={bodyClass}>{children}</div>
    </section>
  );
}

export function Stat({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: "good" | "bad" | "warn" }) {
  const color = tone === "good" ? "text-up" : tone === "bad" ? "text-critical" : tone === "warn" ? "text-warn" : "text-ink";
  return (
    <div className="bg-surface rounded-lg border border-line px-4 py-3 min-w-0">
      <div className="text-xs text-muted">{label}</div>
      <div className={`text-2xl font-semibold mt-1 truncate ${color}`}>{value}</div>
      {hint && <div className="text-xs text-muted mt-1 truncate">{hint}</div>}
    </div>
  );
}

const SEV: Record<Severity, { cls: string; Icon: typeof Info }> = {
  LOW: { cls: "text-muted border-line", Icon: Info },
  MEDIUM: { cls: "text-warn border-warn/40", Icon: AlertTriangle },
  HIGH: { cls: "text-serious border-serious/40", Icon: ShieldAlert },
  CRITICAL: { cls: "text-critical border-critical/50 bg-critical/10", Icon: AlertOctagon },
};

/** Severity always carries an icon and a word, never color alone. */
export function SeverityBadge({ severity }: { severity: Severity | string }) {
  const s = SEV[severity as Severity] ?? SEV.LOW;
  return (
    <span className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-semibold ${s.cls}`}>
      <s.Icon size={12} aria-hidden />{severity}
    </span>
  );
}

const GOOD = ["COMPLETE", "PASSED", "OVERRIDDEN", "ACTIVE", "FILLED", "PROCESSED", "EXECUTED", "APPROVED", "SUCCEEDED", "MITIGATED", "RESOLVED", "HEALTHY", "PUBLISHED", "done", "IDLE", "RESUMED", "CLEARED"];
const WARN = ["PROPOSED", "EXECUTING", "HELD", "FLAGGED", "AWAITING_COMPLIANCE", "REQUESTED", "SELLING", "BUYING", "NO_ACTION", "PENDING", "PARTIALLY_FILLED", "AWAITING_APPROVAL", "WAITING_APPROVAL", "INVESTIGATING", "PROCESSING", "RUNNING", "NEW", "STALE", "PAUSED", "OPEN", "DRAFT", "waiting_approval"];
const BAD = ["REJECTED", "FAILED", "DEAD_LETTERED", "BLOCKED", "DOWN", "HALTED", "CANCELLED", "EXPIRED", "STOPPED", "SUPERSEDED"];

export function StatusBadge({ status }: { status: string }) {
  const tone = GOOD.includes(status) ? "text-up" : WARN.includes(status) ? "text-warn" : BAD.includes(status) ? "text-critical" : "text-muted";
  const Icon = GOOD.includes(status) ? CheckCircle2 : WARN.includes(status) ? Circle : BAD.includes(status) ? AlertTriangle : Circle;
  return (
    <span className={`inline-flex items-center gap-1 text-xs font-medium whitespace-nowrap ${tone}`}>
      <Icon size={12} aria-hidden />{status.replace(/_/g, " ")}
    </span>
  );
}

export function Delta({ value, digits = 2 }: { value: number | null | undefined; digits?: number }) {
  if (value == null) return <span className="text-muted">-</span>;
  const cls = value > 0 ? "text-up" : value < 0 ? "text-critical" : "text-muted";
  return <span className={`num ${cls}`}>{value > 0 ? "▲" : value < 0 ? "▼" : ""} {pct(value, digits)}</span>;
}

export function Button({ children, onClick, variant = "default", disabled, title, busy }:
  { children: ReactNode; onClick?: () => void; variant?: "default" | "primary" | "danger" | "ghost"; disabled?: boolean; title?: string; busy?: boolean }) {
  const styles = {
    default: "bg-raised border-line hover:border-axis text-ink",
    primary: "bg-accent/90 border-accent hover:bg-accent text-white",
    danger: "bg-critical/15 border-critical/60 hover:bg-critical/25 text-critical",
    ghost: "border-transparent hover:bg-raised text-muted hover:text-ink",
  }[variant];
  return (
    <button type="button" title={title} disabled={disabled || busy} onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${styles}`}>
      {busy && <Loader2 size={12} className="animate-spin" />}{children}
    </button>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="text-sm text-muted py-8 text-center">{children}</div>;
}

export function ErrorNote({ error }: { error: string | null }) {
  return error ? <div className="text-xs text-critical py-2">Could not load: {error}</div> : null;
}

export function Mono({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <span className={`font-mono text-[11px] text-muted ${className}`}>{children}</span>;
}

export function Json({ value }: { value: unknown }) {
  return <pre className="text-[11px] leading-relaxed text-muted bg-page rounded p-3 overflow-auto max-h-80 border border-line">{JSON.stringify(value, null, 2)}</pre>;
}

/** Recharts tooltip in the theme's inks: values in text color, the colored swatch carries identity. */
export function ChartTooltip({ active, payload, label, format = (v: number) => String(v), labelFormat = (l: unknown) => String(l) }:
  { active?: boolean; payload?: { name: string; value: number; color: string }[]; label?: unknown; format?: (v: number) => string; labelFormat?: (l: unknown) => string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-md border border-line bg-raised px-3 py-2 text-xs shadow-lg">
      <div className="text-muted mb-1">{labelFormat(label)}</div>
      {payload.map((p) => (
        <div key={p.name} className="flex items-center gap-2">
          <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: p.color }} />
          <span className="text-muted">{p.name}</span>
          <span className="ml-auto num text-ink font-medium">{format(p.value)}</span>
        </div>
      ))}
    </div>
  );
}

/** The validated dark categorical slots, in fixed order (never cycled). */
export const SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05"];
export const GRID = "#303030";
export const AXIS = "#9c9c9c";
/** Legend labels stay in text ink; the swatch beside them carries the series color. */
export const legendText = (value: string) => <span style={{ color: "#efefef" }}>{value}</span>;
