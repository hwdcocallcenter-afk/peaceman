// One place that turns a recorder's LIVE status (server: recorder_monitor.connection_state) into words, tone and times, so the Dashboard,
// Live View, Recorder details, Playback, Camera health and the Cameras page always say the same thing. Pure: tested without a browser.
// Rule: "Online" only when the server's live state is online. The stored (last known) value is shown as history, never as the current state.
import { nowMs, relativeAge } from "./timefmt.ts";

export { relativeAge };

export type LiveState = "online" | "offline" | "unreachable" | "unknown" | "disabled";
export interface Connection {
  state: LiveState; source: "probe" | "manual_check" | "none"; checked_at: string | null; last_success_at: string | null;
  consecutive_failures: number; stale: boolean; message: string;
}
export interface LastKnown { status: string; checked_at: string | null; source: string; message: string }
export interface RecorderLike { status: string; connection?: Connection; last_known?: LastKnown }

const LABEL: Record<LiveState, string> = { online: "Online", offline: "Offline", unreachable: "Unreachable", unknown: "Status unknown", disabled: "Disconnected" };
const TONE: Record<LiveState, "ok" | "bad" | "warn" | "muted"> = { online: "ok", offline: "bad", unreachable: "bad", unknown: "warn", disabled: "muted" };

/** The live state. An answer from an older server without `connection` is treated as unknown, never as online. */
export function liveState(d: RecorderLike): LiveState {
  if (d.connection) return d.connection.state;
  return d.status === "disabled" ? "disabled" : "unknown";
}

export function recorderLabel(d: RecorderLike): string {
  const st = liveState(d);
  if (st === "offline") return d.status === "login_refused" ? "Offline: login refused" : "Offline: service error";
  return LABEL[st];
}
export const recorderTone = (d: RecorderLike) => TONE[liveState(d)];

/** "checked 40 s ago · last success 3 min ago" style detail; times come from the server, `now` is passed in for tests. */
export function recorderDetail(d: RecorderLike, now: number = nowMs()): string {
  const c = d.connection;
  const parts: string[] = [];
  if (!c || c.state === "disabled") return c ? c.message : "No live status from the server.";
  if (c.checked_at) parts.push(`checked ${relativeAge(c.checked_at, now)}`);
  if (c.state !== "online") parts.push(c.last_success_at ? `last success ${relativeAge(c.last_success_at, now)}` : "no success since the server started");
  if (c.message) parts.push(c.message);
  if (c.state === "unknown" && d.last_known?.checked_at) parts.push(`last known: ${d.last_known.status} (manual check ${relativeAge(d.last_known.checked_at, now)})`);
  return parts.join(" · ");
}

/** Counts by live state, for the Dashboard card. "All online" only when every enabled recorder is live-online. */
export function recorderCounts(devs: RecorderLike[]): { total: number; online: number; unreachable: number; offline: number; unknown: number; disabled: number; text: string } {
  const n = { total: devs.length, online: 0, unreachable: 0, offline: 0, unknown: 0, disabled: 0 };
  for (const d of devs) n[liveState(d)] += 1;
  const enabled = n.total - n.disabled;
  const parts = (["unreachable", "offline", "unknown", "disabled"] as const).filter((k) => n[k]).map((k) => `${n[k]} ${k === "unknown" ? "status unknown" : k === "disabled" ? "disconnected" : k}`);
  const text = n.total === 0 ? "None registered" : enabled > 0 && n.online === enabled && !n.disabled ? "All online" : parts.length ? parts.join(" · ") : "All online";
  return { ...n, text };
}
