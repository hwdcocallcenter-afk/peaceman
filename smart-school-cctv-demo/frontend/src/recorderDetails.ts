// Pure helpers for the recorder Details dialog (SmartPSS Device Manager -> device configuration). No credentials are handled here.
import type { ChannelIndex } from "./playbackView.ts";

export interface StorageInfo {
  disks?: number; total_bytes?: number; used_bytes?: number; free_bytes?: number; used_percent?: number | null;
  level?: "ok" | "warning" | "critical" | "unknown"; note?: string; error?: string; status_code?: number; skipped?: boolean;
}
export interface Section { start: string; end: string; kinds: string[] }
export interface ScheduleRow { channel: number; mode?: string; always?: boolean; days?: Record<string, Section[]>; error?: string; skipped?: boolean }  // skipped: not requested because the recorder is not live-online
export interface RetentionRow { channel: number; oldest: string | null; newest: string | null; days_with_recordings: number; index: ChannelIndex }
export interface RecordingStatus {
  recorder: string; recorder_timezone: string; storage: StorageInfo | null; schedules: ScheduleRow[]; retention: RetentionRow[]; scan_enabled: boolean; note: string;
}

/** Warning thresholds, the same numbers the server uses. */
export const WARN_AT = 85;
export const CRITICAL_AT = 95;

export const LEVEL_TEXT: Record<string, string> = {
  ok: "Enough space", warning: "Filling up (85% or more used)", critical: "Nearly full (95% or more used)", unknown: "Capacity not reported",
};

/** Day order of the recorder's schedule table: Dahua documents day 0 as Sunday (not yet confirmed on a real recorder). */
export const DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
export const MODE_TEXT: Record<string, string> = { automatic: "Automatic", manual: "Manual", stopped: "Stopped", unknown: "Not reported" };
const KIND_TEXT: Record<string, string> = { continuous: "continuous", motion: "motion", alarm: "alarm" };

/** "00:00-23:59 continuous" for one schedule section; seconds are dropped because the screen has no use for them. */
export const sectionText = (s: Section): string => `${s.start.slice(0, 5)}-${s.end.slice(0, 5)}${s.kinds.length ? " " + s.kinds.map((k) => KIND_TEXT[k] ?? k).join("+") : ""}`;

/** What one day cell shows: its sections, or an honest "not scheduled" (the recorder lists no recording for that day). */
export const dayText = (secs: Section[] | undefined): string => (secs && secs.length ? secs.map(sectionText).join(", ") : "Not scheduled");

/** One-line summary of a channel's schedule. An error stays an error: it is never turned into "not scheduled". */
export function scheduleSummary(r: ScheduleRow): { tone: "ok" | "warn" | "bad"; text: string } {
  if (r.error) return { tone: "bad", text: r.error };
  if (r.mode === "stopped") return { tone: "warn", text: "Recording is stopped on the recorder" };
  if (r.mode === "manual") return { tone: "warn", text: "Manual recording mode" };
  if (r.always) return { tone: "ok", text: "Recording all day, every day" };
  const days = Object.keys(r.days ?? {}).length;
  return days ? { tone: "ok", text: `Scheduled on ${days} of 7 days` } : { tone: "warn", text: "No recording is scheduled" };
}

/** The percentage of the bar to fill and the colour class for it. */
export function storageBar(s: StorageInfo): { pct: number; tone: "ok" | "warn" | "bad" | "muted" } {
  const p = s.used_percent;
  if (p == null) return { pct: 0, tone: "muted" };
  return { pct: Math.max(0, Math.min(100, p)), tone: p >= CRITICAL_AT ? "bad" : p >= WARN_AT ? "warn" : "ok" };
}

/** The Recordings tab's range line: the oldest and newest recording the list knows, never a guess about the recorder's retention. */
export function availableText(r: RetentionRow): string {
  if (!r.oldest) return "None known";
  return `${r.days_with_recordings} day${r.days_with_recordings === 1 ? "" : "s"} with recordings`;
}
