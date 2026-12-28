// Camera health incidents (Phase 1B, observe-only): pure helpers for the Incidents panel on the Camera health page.
export interface IncidentEvent { ts: string; event: string; detail: string }
export interface Incident {
  id: number; kind: string; kind_label: string; subject: string; state: "open" | "recovering" | "closed"; opened_at: string; recovered_at: string | null; closed_at: string | null;
  flap_count: number; duration_s: number; summary: string; mode: string; would_notify_count: number; notification_sent: boolean; events?: IncidentEvent[];
  parent_id?: number | null; parent_subject?: string | null; covered_by_parent?: boolean;
  affected_camera_count?: number; affected_cameras?: { incident_id: number; camera_id: number | null; subject: string; state: string; closed: boolean }[];
}
export interface IncidentStatus { mode: string; enabled: boolean; running: boolean; warming_up: boolean; sends_notifications: boolean; open_total: number; open_by_kind: Record<string, number>; open_raw_total?: number; correlated_cameras?: number }

/** Badge kind (the existing Badge colours) and wording per incident state. */
export const STATE_LABEL: Record<Incident["state"], [string, string]> = { open: ["Open", "offline"], recovering: ["Recovered, watching", "pending"], closed: ["Closed", "online"] };

export const EVENT_LABEL: Record<string, string> = { opened: "Opened", updated: "Updated", recovered: "Recovered", reopened: "Failed again, re-opened", closed: "Closed" };

/** "45 s", "3 min", "2 h 5 min" from a number of seconds (the server measures it, so no page keeps its own clock). */
export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 90) return `${s} s`;
  const m = Math.round(s / 60);
  return m < 90 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

/** The list as the panel shows it: one row per root cause. A camera incident that is part of a recorder outage listed here moves under that outage (it is still its own
 *  incident with its own log); a camera incident whose outage is not in the list, or is already closed, stays a row of its own. */
export interface Row { incident: Incident; children: Incident[] }
export function groupIncidents(list: Incident[]): Row[] {
  const ids = new Set(list.map((i) => i.id));
  const nested = (i: Incident) => i.parent_id != null && ids.has(i.parent_id) && i.covered_by_parent === true;
  const kids = new Map<number, Incident[]>();
  for (const i of list) if (nested(i)) kids.set(i.parent_id!, [...(kids.get(i.parent_id!) ?? []), i]);
  return list.filter((i) => !nested(i)).map((i) => ({ incident: i, children: (kids.get(i.id) ?? []).sort((a, b) => a.id - b.id) }));
}

/** "1 recorder outage affecting 4 cameras" and similar, from the headline counts (the camera incidents inside an outage are not counted again). */
export function headlineText(st: IncidentStatus | null): string {
  if (!st || !st.open_total) return "";
  const n = st.correlated_cameras ?? 0;
  const base = `${st.open_total} open ${st.open_total === 1 ? "incident" : "incidents"}`;
  return n > 0 ? `${base}, ${n} ${n === 1 ? "camera" : "cameras"} affected by a recorder outage` : base;
}

/** One honest line about what the engine does: it records, it does not notify. */
export function modeNote(st: IncidentStatus | null): string {
  if (!st) return "";
  if (!st.enabled) return "The incident engine is switched off (HEALTH_INCIDENTS_ENABLED=false).";
  if (st.warming_up) return "Observe-only. The engine has just started and is not judging yet while cameras connect.";
  return st.sends_notifications ? "" : "Observe-only: incidents are recorded here. No SMS or email is sent.";
}
