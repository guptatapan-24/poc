const inrFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const priceFmt = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** Indian grouping: 12,00,000. Compact: 12.0 L / 1.2 Cr. */
export const inr = (v: number | null | undefined) => (v == null ? "-" : `₹${inrFmt.format(v)}`);
export const inrCompact = (v: number) => {
  const a = Math.abs(v);
  if (a >= 1e7) return `₹${(v / 1e7).toFixed(2)} Cr`;
  if (a >= 1e5) return `₹${(v / 1e5).toFixed(2)} L`;
  return `₹${inrFmt.format(v)}`;
};
export const price = (v: number | null | undefined) => (v == null ? "-" : priceFmt.format(v));
export const pct = (v: number | null | undefined, digits = 2) => (v == null ? "-" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`);
export const num = (v: number | null | undefined) => (v == null ? "-" : inrFmt.format(v));
export const time = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleTimeString("en-GB") : "-");
export const dateTime = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString("en-GB", { hour12: false, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "-";
export const ago = (iso: string | null | undefined) => {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  return `${Math.floor(s / 3600)}h ago`;
};
export const humanize = (s: string) => s.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase());
