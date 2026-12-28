// Pure helpers of the Smart CCTV Dashboard: every number and line on it is computed here from real records, so it can be tested without a browser.
// Rule: a figure that is not known is null (the screen says "not reported"); nothing is estimated, and an unidentified face is never an alarm.

import { compareCodes } from "./liveView.ts";
import { type Connection, liveState, recorderCounts, recorderLabel } from "./recorderStatus.ts";

export type Tone = "critical" | "warning" | "review" | "info";

export interface CamLite { id: number; code: string; name: string; source_type: string; source_state: "LIVE" | "VIDEO DEMO" | "DISCONNECTED" | "UNCONFIGURED"; last_frame_at: string | null; last_error_at: string | null }
export interface RecorderLite { id: number; name: string; host: string; status: string; channel_count: number | null; channels: { channel: number; state: string }[]; connection?: Connection }
export interface StorageRow { id: number; name: string; status: string; error: string | null; as_of: number | null; storage: { used_percent: number | null; used_bytes?: number; free_bytes?: number; total_bytes?: number; level?: string } | null }
export interface AlertLite { id: number; kind: string; status: string; created_at: string; event: { priority: string; rule_name: string | null; camera: { code: string; name: string }; student: { full_name: string } | null; outcome: string } }
export interface EventLite { id: number; ts: string; outcome: string; detail: string; input_source: string; camera: { code: string; name: string }; student: { full_name: string; student_code: string } | null }

export const WARN_AT = 85;
export const CRITICAL_AT = 95;
export const GRID_SIZES = [4, 9, 16] as const;

/** Cameras that count towards "online": every configured source except a browser webcam that is not running. Only LIVE is online; demo footage is never counted as a camera. */
export function camerasOnline(cams: CamLite[]): { online: number; total: number; demo: number; pct: number | null } {
  const configured = cams.filter((c) => c.source_state !== "UNCONFIGURED");
  const online = configured.filter((c) => c.source_state === "LIVE").length;
  const demo = configured.filter((c) => c.source_state === "VIDEO DEMO").length;
  return { online, total: configured.length, demo, pct: configured.length ? Math.round((online / configured.length) * 1000) / 10 : null };
}

/** Recorder counts from the LIVE status only (recorderStatus.ts); a stored "online" never counts. `text` is the card sentence ("All online", "1 unreachable"...). */
export function recorderSummary(devs: RecorderLite[]): { count: number; offline: number; channelsOnline: number; channelsTotal: number; text: string } {
  const up = devs.filter((d) => liveState(d) === "online");
  const chans = (d: RecorderLite) => d.channels.filter((c) => c.state !== "empty");
  return { count: devs.length, offline: devs.length - up.length, text: recorderCounts(devs).text,
    channelsOnline: up.reduce((n, d) => n + chans(d).filter((c) => c.state === "online").length, 0), channelsTotal: devs.reduce((n, d) => n + chans(d).length, 0) };
}

/** The fullest recorder decides the card: a nearly full disk on one recorder is not averaged away by an empty one. */
export function storageSummary(rows: StorageRow[]): { pct: number | null; level: "ok" | "warning" | "critical" | "unknown"; freeBytes: number | null; reported: number; of: number } {
  const known = rows.filter((r) => r.storage && r.storage.used_percent != null);
  if (!known.length) return { pct: null, level: "unknown", freeBytes: null, reported: 0, of: rows.length };
  const worst = known.reduce((a, b) => ((b.storage!.used_percent as number) > (a.storage!.used_percent as number) ? b : a));
  const pct = worst.storage!.used_percent as number;
  return { pct, level: pct >= CRITICAL_AT ? "critical" : pct >= WARN_AT ? "warning" : "ok", freeBytes: worst.storage!.free_bytes ?? null, reported: known.length, of: rows.length };
}

const RANK: Record<Tone, number> = { critical: 0, warning: 1, review: 2, info: 3 };
export interface AlarmItem { key: string; tone: Tone; title: string; where: string; ts: string | null }

/** The alarm queue: real problems and real alerts waiting for review. A face that is merely unknown is NOT a problem and never gets a severity:
 *  alerts of that kind are shown as plain "for review" information, never critical or warning. */
export function alarmQueue(p: { cams: CamLite[]; recorders: RecorderLite[]; storage: StorageRow[]; alerts: AlertLite[] }): AlarmItem[] {
  const out: AlarmItem[] = [];
  for (const c of p.cams) {
    if (c.source_state === "DISCONNECTED" && c.source_type !== "webcam") out.push(  // a browser webcam that nobody started is a choice, not a fault: it is shown on its camera card instead
      { key: `cam-${c.id}`, tone: "warning", title: "Camera offline", where: `${c.code} ${c.name}`, ts: c.last_error_at ?? c.last_frame_at });
  }
  for (const d of p.recorders) {
    const st = liveState(d);
    if (st !== "online") out.push({ key: `nvr-${d.id}`, tone: "warning", title: st === "disabled" ? "Recorder disconnected by an administrator" : `Recorder ${recorderLabel(d).toLowerCase()}`, where: `${d.name} (${d.host})`, ts: d.connection?.checked_at ?? null });
  }
  for (const s of p.storage) {
    const pct = s.storage?.used_percent;
    if (pct != null && pct >= CRITICAL_AT) out.push({ key: `disk-${s.id}`, tone: "critical", title: `Disk nearly full (${pct}%)`, where: s.name, ts: null });
    else if (pct != null && pct >= WARN_AT) out.push({ key: `disk-${s.id}`, tone: "warning", title: `Disk filling up (${pct}%)`, where: s.name, ts: null });
  }
  for (const a of p.alerts) {
    if (a.status !== "pending") continue;
    const e = a.event;
    const where = `${e.camera.code} ${e.camera.name}`;
    if (a.kind === "unrecognized" || e.outcome === "unrecognized") out.push({ key: `alert-${a.id}`, tone: "info", title: "Unidentified face, for review", where, ts: a.created_at });
    else if (a.kind === "rule_match") out.push({ key: `alert-${a.id}`, tone: e.priority === "high" ? "critical" : "warning", title: e.rule_name ? `Watch rule: ${e.rule_name}` : "Watch rule matched", where, ts: a.created_at });
    else out.push({ key: `alert-${a.id}`, tone: "review", title: a.kind === "cross_branch" ? "Registered person seen at another branch" : "Match waiting for review", where, ts: a.created_at });
  }
  return out.sort((a, b) => RANK[a.tone] - RANK[b.tone] || (b.ts ?? "").localeCompare(a.ts ?? ""));
}

export function healthOverall(p: { queue: AlarmItem[]; liveConnected: boolean }): { level: "normal" | "attention" | "critical"; text: string } {
  if (p.queue.some((q) => q.tone === "critical")) return { level: "critical", text: "Critical" };
  if (p.queue.some((q) => q.tone === "warning") || !p.liveConnected) return { level: "attention", text: "Attention" };
  return { level: "normal", text: "Normal" };
}

export const TONE_LABEL: Record<Tone, string> = { critical: "Critical", warning: "Warning", review: "Review", info: "Info" };

/** Registered people recognised lately. Only events that name a registered (consenting) person are listed; the result is a provisional similarity match, never proof. */
export function recognitionRows(events: EventLite[], max = 6): EventLite[] {
  return events.filter((e) => e.student !== null && e.outcome !== "unrecognized" && e.outcome !== "technical").slice(0, max);
}

export const initials = (name: string): string => name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";

/** One plain line for the Recent Events panel and the colour of its dot. */
export function eventLine(e: EventLite): { text: string; dot: "ok" | "warn" | "info" | "muted" } {
  if (e.outcome === "technical") {
    const bad = /disconnect|unreachable|offline|fail|stall/i.test(e.detail);
    return { text: `${e.detail.replace(/;\s*no recognition performed\.?$/i, "").replace(/\.$/, "")}`, dot: bad ? "warn" : "ok" };
  }
  if (e.outcome === "unrecognized") return { text: "Unidentified face (no identity claimed)", dot: "muted" };
  return { text: e.student ? `Provisional match: ${e.student.full_name}` : "Recognition event", dot: "info" };
}

/** Bits per second shown the way the panel reads it. */
export function rateText(bytesPerSecond: number | null): string {
  if (bytesPerSecond == null) return "not measured";
  const bits = bytesPerSecond * 8;
  if (bits >= 1e9) return `${(bits / 1e9).toFixed(1)} Gbps`;
  if (bits >= 1e6) return `${(bits / 1e6).toFixed(1)} Mbps`;
  if (bits >= 1e3) return `${Math.round(bits / 1e3)} kbps`;
  return `${Math.round(bits)} bps`;
}

export function bytesText(n: number | null | undefined): string {
  if (n == null) return "?";
  const u = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${u[i]}`;
}

/** The cameras that can show a server picture, in the order the wall fills them; the browser webcam and unconfigured channels have none. */
export function gridCameras<T extends { source_type: string; code?: string }>(cams: T[], size: number): T[] {
  return cams.filter((c) => c.source_type !== "webcam" && c.source_type !== "none").sort((a, b) => compareCodes(a.code ?? "", b.code ?? "")).slice(0, size);  // by camera number
}

export const gridCols = (size: number): number => (size <= 1 ? 1 : size <= 4 ? 2 : size <= 9 ? 3 : 4);
