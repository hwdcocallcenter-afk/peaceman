// Time display. Stored timestamps are always UTC (the API ends them with "Z"). They are shown in the configured display
// zone WITH the zone name, and the UTC value is always available, so nothing is silently read as local time.
let zone = "UTC";

export const setDisplayTimezone = (tz: string): void => { zone = tz || "UTC"; };
export const getDisplayTimezone = (): string => zone;

/** A timestamp without a zone is treated as UTC (that is what the server stores), never as the browser's local time. */
export function parseUtc(iso: string): Date {
  return new Date(/(Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`);
}

export function formatInZone(iso: string, tz: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: tz, day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
    hour12: false, timeZoneName: "short",
  }).format(parseUtc(iso));
}

/** Calendar date only, in the display zone (a late-evening UTC time can already be the next day in Mogadishu). */
export const fmtDate = (iso: string): string => new Intl.DateTimeFormat("en-GB", { timeZone: zone, day: "2-digit", month: "short", year: "numeric" }).format(parseUtc(iso));
export const utcText = (iso: string): string => parseUtc(iso).toISOString().replace("T", " ").slice(0, 19) + " UTC";
export const fmtTime = (iso: string): string => formatInZone(iso, zone);

/** Calendar date (YYYY-MM-DD) and hour (0-23) of an instant in a time zone, for grouping events by day and hour. */
export function zoneParts(iso: string, tz: string): { date: string; hour: number } {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", hourCycle: "h23" })
    .formatToParts(parseUtc(iso));
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return { date: `${get("year")}-${get("month")}-${get("day")}`, hour: Number(get("hour")) % 24 };
}

/** Today's calendar date in the zone (daysAgo = 1 gives yesterday). `now` is injectable for tests. */
export const todayInZone = (tz: string, daysAgo = 0, now: Date = new Date()): string =>
  zoneParts(new Date(now.getTime() - daysAgo * 86400000).toISOString(), tz).date;
/** The value of a datetime-local input (the person's own computer time) as an ISO instant for the server. */
export const localInputToIso = (v: string): string => (v ? new Date(v).toISOString() : "");
/** A time for display that can never throw: a missing or malformed value shows "-" (or the raw text) instead of crashing the page. */
export function safeTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  try { return fmtTime(iso); } catch { return iso; }
}
export const fullTime = (iso: string): string => `${fmtTime(iso)} (${utcText(iso)})`;
/** Milliseconds now (for elapsed-time counters such as a running recording). */
export const nowMs = (): number => Date.now();
/** "YYYYMMDD-HHMMSS" of an instant in the display zone, for the names of saved snapshots and recordings. `now` is injectable for tests. */
export function fileStamp(now: Date = new Date(), tz: string = zone): string {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" })
    .formatToParts(now);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "00";
  return `${get("year")}${get("month")}${get("day")}-${get("hour")}${get("minute")}${get("second")}`;
}


// ---- recorder time: wall-clock times in another zone (the recorder's) -> UTC instants. All date maths stays in this file.
function offsetMs(utcMs: number, tz: string): number {
  const p = new Intl.DateTimeFormat("en-GB", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })
    .formatToParts(new Date(utcMs)).reduce<Record<string, number>>((a, x) => { if (x.type !== "literal") a[x.type] = Number(x.value); return a; }, {});
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - Math.floor(utcMs / 1000) * 1000;
}

/** The UTC instant at which the wall clock in `tz` reads date (YYYY-MM-DD) hh:mm. */
export function localToUtc(date: string, hh: number, mm: number, tz: string): Date {
  const [y, m, d] = date.split("-").map(Number);
  const guess = Date.UTC(y, m - 1, d, hh, mm, 0);
  let ms = guess - offsetMs(guess, tz);
  ms = guess - offsetMs(ms, tz);
  return new Date(ms);
}

export function dayRange(date: string, tz: string): { start: Date; end: Date } {
  const [y, m, d] = date.split("-").map(Number);
  const next = new Date(Date.UTC(y, m - 1, d + 1)).toISOString().slice(0, 10);
  return { start: localToUtc(date, 0, 0, tz), end: localToUtc(next, 0, 0, tz) };
}

/** The current year and month on the wall clock of `tz`. */
export function currentMonth(tz: string): { y: number; m: number } {
  const [y, m] = new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit" }).format(new Date()).split("-").map(Number);
  return { y, m };
}

export const msOf = (iso: string): number => parseUtc(iso).getTime();

/** "HH:MM" of an instant on the wall clock of `tz` (for time pickers that follow the recorder zone). */
export const clockInZone = (d: Date, tz: string): string =>
  new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(d);

/** A Date from milliseconds since 1970 (UTC). */
export const dateFromMs = (ms: number): Date => new Date(ms);

/** "YYYY-MM-DD HH:MM:SS" of an instant on the wall clock of `tz` (the stamp SmartPSS draws on a playback window). */
export function stampInZone(d: Date, tz: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(d);
  const g = (t: string) => parts.find((p) => p.type === t)?.value ?? "00";
  return `${g("year")}-${g("month")}-${g("day")} ${g("hour")}:${g("minute")}:${g("second")}`;
}

/** "05:41:12" of an instant on the wall clock of `tz` (the time column of the Dashboard lists). */
export const timeInZone = (iso: string, tz: string = zone): string =>
  new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).format(parseUtc(iso));

/** The running clock of the top bar: weekday/date and time with seconds, the zone's own short name. */
export function clockParts(d: Date, tz: string = zone): { date: string; time: string; zone: string } {
  const date = new Intl.DateTimeFormat("en-GB", { timeZone: tz, weekday: "short", day: "2-digit", month: "short", year: "numeric" }).format(d).replace(/,/g, "");
  const time = new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).format(d);
  const z = new Intl.DateTimeFormat("en-GB", { timeZone: tz, timeZoneName: "short" }).formatToParts(d).find((p) => p.type === "timeZoneName")?.value ?? tz;
  return { date, time, zone: z };
}

/** "just now", "40 s ago", "12 min ago", "3 h ago", "5 d ago". */
export function relativeAge(iso: string, now: number = Date.now()): string {
  const s = Math.max(0, Math.round((now - msOf(iso)) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 172800) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}
