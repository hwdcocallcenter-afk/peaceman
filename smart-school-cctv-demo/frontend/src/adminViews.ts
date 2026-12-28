// Pure helpers for the Incidents, Sites, Settings and Reports pages. Every figure comes from a real API answer; nothing is estimated.
import { KIND_LABEL, KIND_ORDER, type EventCenterData } from "./eventCenterView.ts";

// ---------------------------------------------------------------- incidents (camera / recorder health incidents, /api/health-incidents)
export interface IncidentRow {
  id: number; kind: string; kind_label: string; subject: string; camera_id: number | null; nvr_id: number | null; state: string;
  opened_at: string | null; last_bad_at: string | null; recovered_at: string | null; closed_at: string | null; flap_count: number; summary: string | null;
  duration_s: number; parent_id: number | null; parent_subject: string | null; covered_by_parent: boolean;
  affected_camera_count?: number; affected_cameras?: { incident_id: number; camera_id: number | null; subject: string; state: string; closed: boolean }[];
  events?: { ts: string | null; event: string; detail: string | null }[];
}

/** "3 h 05 min", "12 min", "40 s": a duration the operator can read at a glance. */
export function durationText(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return "-";
  const s = Math.floor(seconds);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h ${String(m % 60).padStart(2, "0")} min`;
  return `${Math.floor(h / 24)} d ${h % 24} h`;
}

/** Tone of an incident: open and still failing = critical, open but recovering = warning, closed = ok. The word is always shown with it. */
export function incidentTone(r: Pick<IncidentRow, "closed_at" | "recovered_at" | "state">): { tone: "bad" | "warn" | "ok"; word: string } {
  if (r.closed_at) return { tone: "ok", word: "Closed" };
  if (r.recovered_at) return { tone: "warn", word: "Recovering" };
  return { tone: "bad", word: "Open" };
}

/** The kinds present in a list, for the filter (labels come from the server). */
export function incidentKinds(rows: IncidentRow[]): { kind: string; label: string }[] {
  const seen = new Map<string, string>();
  for (const r of rows) if (!seen.has(r.kind)) seen.set(r.kind, r.kind_label || r.kind);
  return [...seen].map(([kind, label]) => ({ kind, label })).sort((a, b) => a.label.localeCompare(b.label));
}

// ---------------------------------------------------------------- sites (branches + per-site camera health)
export interface SiteLite { id: number; name: string; city: string; active: boolean }
export interface HealthLite { id: number; code: string; name: string; branch: string; health_state: string }
export interface SiteRollup { site: SiteLite; cameras: number; healthy: number; problems: number; demo: number; notMonitored: number; level: "ok" | "warn" | "bad" | "none" }

const PROBLEM = new Set(["offline", "reconnecting", "no_recent_frames"]);
/** Cameras per site by health state. Health rows carry the site NAME (that is what /api/cameras/health returns), so they are matched by name. */
export function siteRollup(sites: SiteLite[], health: HealthLite[]): SiteRollup[] {
  return sites.map((site) => {
    const mine = health.filter((h) => h.branch === site.name);
    const healthy = mine.filter((h) => h.health_state === "healthy").length;
    const problems = mine.filter((h) => PROBLEM.has(h.health_state)).length;
    const demo = mine.filter((h) => h.health_state === "demo").length;
    const notMonitored = mine.length - healthy - problems - demo;
    const level: SiteRollup["level"] = mine.length === 0 ? "none" : problems === 0 ? "ok" : problems >= Math.max(1, healthy) ? "bad" : "warn";
    return { site, cameras: mine.length, healthy, problems, demo, notMonitored, level };
  });
}

// ---------------------------------------------------------------- settings (read-only view of /api/config and status endpoints)
export type Row = [label: string, value: string];
export function configRows(c: Record<string, unknown>): Row[] {
  const yes = (v: unknown) => (v === true ? "Yes" : v === false ? "No" : "-");
  const num = (v: unknown, unit = "") => (typeof v === "number" ? `${v}${unit}` : "-");
  return [
    ["Display language", c.display_language === "en" ? "English" : c.display_language === "so" ? "Somali" : String(c.display_language ?? "-")],
    ["Time zone", String(c.timezone ?? "-")],
    ["Event retention", typeof c.retention_days === "number" ? (c.retention_days > 0 ? `${c.retention_days} days` : "Never purged") : "-"],
    ["Repeat-detection cooldown", num(c.cooldown_seconds, " s")],
    ["Frames analysed per second", num(c.process_fps)],
    ["Face engine available", yes(c.face_engine_available)],
    ["Evidence frames stored", yes(c.evidence_enabled)],
    ["Evidence for unidentified faces", yes(c.evidence_unknown_faces)],
    ["Alerts for unidentified faces", yes(c.unknown_face_alerts)],
    ["Encryption at rest", yes(c.encryption_at_rest)],
    ["Liveness (anti-spoofing) detection", yes(c.liveness_detection)],
    ["AI summaries configured", yes(c.ai_configured)],
    ["SMS configured", yes(c.sms_configured)],
    ["Largest upload", num(c.max_upload_mb, " MB")],
  ];
}

// ---------------------------------------------------------------- reports (from /api/event-center)
export interface KindRow { kind: string; label: string; total: number; processed: number; pending: number }
export function kindRows(d: EventCenterData): KindRow[] {
  const keys = [...KIND_ORDER, ...Object.keys(d.by_kind).filter((k) => !(KIND_ORDER as readonly string[]).includes(k))];
  return keys.filter((k) => d.by_kind[k]).map((k) => ({ kind: k, label: KIND_LABEL[k] ?? k, ...d.by_kind[k] }));
}
export function dayTotals(d: EventCenterData): { date: string; total: number }[] {
  return d.trend.map((t) => ({ date: t.date, total: KIND_ORDER.reduce((s, k) => s + (t[k] ?? 0), 0) }));
}

/** RFC 4180 CSV: fields with a comma, quote or line break are quoted; quotes doubled. Formula-looking cells are prefixed so spreadsheets do not run them. */
export function toCsv(rows: (string | number | null | undefined)[][]): string {
  const cell = (v: string | number | null | undefined) => {
    let s = v == null ? "" : String(v);
    if (/^[=+\-@]/.test(s)) s = `'${s}`;
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return rows.map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";
}

export function reportCsv(d: EventCenterData): string {
  const rows: (string | number | null)[][] = [["Section", "Item", "Total", "Processed", "Pending"]];
  for (const r of kindRows(d)) rows.push(["Alerts by type", r.label, r.total, r.processed, r.pending]);
  for (const t of dayTotals(d)) rows.push(["Alerts per day", t.date, t.total, null, null]);
  for (const c of d.top_cameras) rows.push(["Cameras with pending alerts", `${c.code} ${c.name}`, null, null, c.pending]);
  return toCsv(rows);
}

// ---------------------------------------------------------------- roles (what the server enforces today)
/** The two roles the server knows (auth.ROLE_OF). Pages are filtered with the same rule App.tsx uses: administrator-only pages are hidden from reviewers and refused by the server. */
export function roleAccess(nav: [string, string, boolean, string][]): { page: string; label: string; admin: boolean; reviewer: boolean }[] {
  return nav.map(([page, label, adminOnly]) => ({ page, label, admin: true, reviewer: !adminOnly }));
}
