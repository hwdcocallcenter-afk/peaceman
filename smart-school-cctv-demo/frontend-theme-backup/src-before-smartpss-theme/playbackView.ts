import { dateFromMs, msOf } from "./timefmt.ts";
export { dayRange, localToUtc } from "./timefmt.ts";
// Playback helpers (pure, tested): day boundaries in the RECORDER's zone, timeline bars, calendar grid, clip range checks.
export interface Period { channel: number; start: string; end: string; kind: string; seconds: number }

/** Bars for a 24 h timeline: left/width in percent of the day. Pieces outside the day are clipped; empty ones dropped. */
export function bars(periods: Period[], day: { start: Date; end: Date }): { left: number; width: number; kind: string }[] {
  const span = day.end.getTime() - day.start.getTime();
  const out: { left: number; width: number; kind: string }[] = [];
  for (const p of periods) {
    const s = Math.max(msOf(p.start), day.start.getTime());
    const e = Math.min(msOf(p.end), day.end.getTime());
    if (e > s) out.push({ left: (100 * (s - day.start.getTime())) / span, width: (100 * (e - s)) / span, kind: p.kind });
  }
  return out;
}

const dow = (y: number, m: number, d: number) => (Math.floor(((Date.UTC(y, m - 1, d) / 86400000) + 4)) % 7 + 7) % 7;
const daysIn = (y: number, m: number) => [31, (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1];

/** Month grid, Monday first: null for padding cells, otherwise the YYYY-MM-DD string. */
export function monthGrid(year: number, month: number): (string | null)[] {
  const lead = (dow(year, month, 1) + 6) % 7;
  const n = daysIn(year, month);
  const cells: (string | null)[] = Array(lead).fill(null);
  for (let d = 1; d <= n; d++) cells.push(`${year}-${String(month).padStart(2, "0")}-${String(d).padStart(2, "0")}`);
  while (cells.length % 7) cells.push(null);
  return cells;
}

export const MAX_CLIP_MINUTES = 30;

/** null when the clip range is fine, otherwise the reason (shown to the operator). */
export function clipProblem(start: Date, end: Date, periods: Period[]): string | null {
  if (!(end > start)) return "The end time must be after the start time.";
  if ((end.getTime() - start.getTime()) / 60000 > MAX_CLIP_MINUTES) return `Choose at most ${MAX_CLIP_MINUTES} minutes for one clip.`;
  const covered = periods.some((p) => msOf(p.end) > start.getTime() && msOf(p.start) < end.getTime());
  return covered ? null : "The recorder reported no recording in that period.";
}

export const SPEEDS = [0.5, 1, 2, 4, 8];

// ---- player (browser playback of recorder footage)
export const MAX_PLAY_CHANNELS = 6;

/** Where an instant sits in a day, 0..1 (clamped), for the position slider. */
export function dayFraction(iso: string, day: { start: Date; end: Date }): number {
  const span = day.end.getTime() - day.start.getTime();
  return Math.max(0, Math.min(1, (msOf(iso) - day.start.getTime()) / span));
}

/** The instant a click at `f` (0..1) of the day points to. */
export const fractionTime = (f: number, day: { start: Date; end: Date }): Date =>
  dateFromMs(day.start.getTime() + Math.max(0, Math.min(1, f)) * (day.end.getTime() - day.start.getTime()));

/** Channels chosen for playback: toggled on and off, at most MAX_PLAY_CHANNELS (a recorder limits how many streams it serves), kept in order. */
export function toggleChannel(sel: number[], ch: number, max = MAX_PLAY_CHANNELS): number[] {
  if (sel.includes(ch)) return sel.filter((c) => c !== ch);
  return sel.length >= max ? sel : [...sel, ch].sort((a, b) => a - b);
}

export const PLAY_STATE_TEXT: Record<string, string> = {
  opening: "Opening...", playing: "Playing", paused: "Paused", ended: "End of this stretch", error: "Could not play", closed: "Closed",
};

/** Elapsed time of day as HH:MM:SS. */
export const clockText = (ms: number): string => {
  const s = Math.max(0, Math.floor(ms / 1000));
  return [Math.floor(s / 3600), Math.floor((s % 3600) / 60), s % 60].map((n) => String(n).padStart(2, "0")).join(":");
};

// ---- automatic recording discovery (what the recorder holds, read ahead of time)
export interface ChannelIndex {
  channel: number; status: string; message: string; as_of: string | null; partial_days: string[]; clock_offset_s: number | null; clock_warning: boolean; periods: number;
}
export interface ScanStatus { recorder: string; scan_enabled: boolean; interval_s: number; backfill_days: number; note: string; channels: ChannelIndex[] }

/** "just now", "3 min ago", "2 h ago", "4 days ago" for the moment a recording list was last read. */
export function ageText(iso: string | null, nowMillis: number): string {
  if (!iso) return "never";
  const s = Math.max(0, Math.round((nowMillis - msOf(iso)) / 1000));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export const INDEX_STATUS_TEXT: Record<string, string> = {
  disabled: "Automatic discovery is off", never_scanned: "Not scanned yet", scanning: "Reading the recorder...", ok: "Up to date", stale: "Out of date",
  partial: "Some days incomplete", no_recordings: "No recordings found", unreachable: "Recorder not reachable", login_refused: "Login refused (paused)",
  unsupported_api: "Recorder cannot list recordings", channel_empty: "Empty channel", error: "Scan failed",
};

/** The one line shown under Search: what is known about the recordings of the first ticked channel, and how old it is. Never an empty result standing for "unknown". */
export function indexLine(st: ChannelIndex | undefined, enabled: boolean, nowMillis: number): { tone: "ok" | "warn" | "bad" | "muted"; text: string } {
  if (!enabled) return { tone: "muted", text: INDEX_STATUS_TEXT.disabled };
  if (!st) return { tone: "muted", text: "Tick a channel to see its recording list status." };
  const base = INDEX_STATUS_TEXT[st.status] ?? st.status;
  const age = st.as_of ? ` - updated ${ageText(st.as_of, nowMillis)}` : "";
  const tone = st.status === "ok" ? "ok" : ["unreachable", "login_refused", "unsupported_api", "error"].includes(st.status) ? "bad" : st.status === "scanning" ? "muted" : "warn";
  return { tone, text: `${base}${age}` };
}

export const fmtBytes = (n: number | null | undefined): string => {
  if (n == null) return "-";
  const u = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${u[i]}`;
};
