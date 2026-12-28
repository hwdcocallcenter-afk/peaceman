// Pure helpers for the Event Center page (SmartPSS-style statistics), tested without a browser.
export interface KindCount { total: number; processed: number; pending: number }
export interface TrendDay { date: string; cross_branch: number; rule_match: number; unrecognized: number; recognition: number }
export interface EventCenterData {
  days: number; timezone: string; window_total: number; window_processed: number; processing_rate: number | null;
  pending_total: number; pending_by_kind: Record<string, number>; oldest_pending_at: string | null; oldest_pending_hours: number | null;
  by_kind: Record<string, KindCount>; trend: TrendDay[]; top_cameras: { code: string; name: string; pending: number }[];
}

export const KIND_ORDER = ["cross_branch", "rule_match", "unrecognized", "recognition"] as const;
export const KIND_LABEL: Record<string, string> = { cross_branch: "Cross-site warning", rule_match: "Rule triggered", unrecognized: "Unidentified face", recognition: "Registered person recognised" };
export const KIND_COLOR: Record<string, string> = { cross_branch: "#ef4444", rule_match: "#f59e0b", unrecognized: "#8b93a3", recognition: "#22c55e" };

/** Ring of the processing rate: stroke-dasharray for a circle of radius r (null rate = no alerts in the window: an empty ring, never 0% or 100%). */
export function ringDash(rate: number | null, r = 54): { dash: string; label: string } {
  const c = 2 * Math.PI * r;
  if (rate == null) return { dash: `0 ${c.toFixed(2)}`, label: "-" };
  const clamped = Math.max(0, Math.min(100, rate));
  return { dash: `${((c * clamped) / 100).toFixed(2)} ${c.toFixed(2)}`, label: `${Number.isInteger(rate) ? rate : rate.toFixed(1)}%` };
}

/** Stacked bars of the trend: heights as fractions of the busiest day, one segment per kind (so a quiet week is still readable). */
export function trendBars(trend: TrendDay[]): { date: string; total: number; segments: { kind: string; n: number; frac: number }[]; frac: number }[] {
  const totals = trend.map((t) => KIND_ORDER.reduce((s, k) => s + t[k], 0));
  const max = Math.max(1, ...totals);
  return trend.map((t, i) => ({ date: t.date, total: totals[i], frac: totals[i] / max,
    segments: KIND_ORDER.filter((k) => t[k] > 0).map((k) => ({ kind: k, n: t[k], frac: t[k] / max })) }));
}

/** "5 hours", "3 days": how long the oldest unprocessed alert has been waiting. */
export function ageText(hours: number | null): string {
  if (hours == null) return "none waiting";
  if (hours < 1) return "under an hour";
  if (hours < 48) return `${Math.round(hours)} hour${Math.round(hours) === 1 ? "" : "s"}`;
  return `${Math.round(hours / 24)} days`;
}

/** Short day label for the trend axis: "30 Oct". */
export function dayLabel(date: string): string {
  const [, m, d] = date.split("-");
  const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(m) - 1] ?? m;
  return `${Number(d)} ${mon}`;
}

/** Rate shown with an honest caption: it is the share of the alerts of the window that a person has already handled. */
export const rateCaption = (d: Pick<EventCenterData, "window_total" | "window_processed" | "days">): string =>
  d.window_total ? `${d.window_processed} of ${d.window_total} alerts of the last ${d.days} days handled` : `No alerts in the last ${d.days} days`;
