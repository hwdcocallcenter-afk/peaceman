// Pure helpers for the Camera health page: the latency check and the display of the pipeline measurements. Tested without a browser.

export interface Summary { n: number; median: number; p95: number; max: number }

/** A stopwatch reading in milliseconds (not a date: the page never builds its own calendar time). Wraps are handled by formatClock. */
export const clockMs = (): number => performance.timeOrigin + performance.now();

/** The clock shown beside the camera picture: seconds and milliseconds of the current minute, "SS.mmm". */
export function formatClock(ms: number): string {
  const m = ((ms % 60000) + 60000) % 60000;
  return `${String(Math.floor(m / 1000)).padStart(2, "0")}.${String(Math.floor(m % 1000)).padStart(3, "0")}`;
}

/** What the person read inside the camera picture ("12.345", "12,345", "7"), in milliseconds into the minute; null when it is not a clock reading. */
export function parseClockReading(text: string): number | null {
  const t = text.trim().replace(",", ".");
  if (!/^\d{1,2}(\.\d{1,3})?$/.test(t)) return null;
  const s = Number(t);
  return s >= 0 && s < 60 ? Math.round(s * 1000) : null;
}

export interface Latency { ms: number | null; problem: string | null }

/** Delay between the clock now (frozen when the person pressed Freeze) and the clock visible in the frozen camera picture. Both clocks wrap every minute. A
 *  result over 30 s cannot be a delay of this path (more likely a misread digit), so it is refused instead of reported. */
export function latencyFromReadings(frozenMs: number, pictureMs: number | null): Latency {
  if (pictureMs === null) return { ms: null, problem: "Type the seconds shown inside the camera picture, for example 12.345." };
  const d = (((frozenMs % 60000) - pictureMs) % 60000 + 60000) % 60000;
  if (d > 30000) return { ms: null, problem: "That reading is more than 30 s away from the clock. Check the digits, or that the camera really shows this screen." };
  return { ms: Math.round(d), problem: null };
}

export const LATENCY_LIMITS = [
  "This measures what you see: the clock on this screen minus the clock the camera shows of it, so it includes the camera's own encoding, the network, decoding, the server's preview picture (built about 5 times a second) and this page's picture refresh.",
  "It is not a split of those parts, and it is not a measurement of the recognition delay (that is in the table above).",
  "Reading the digits by eye is accurate to about one frame of the camera (40 ms at 25 fps) and the screen's own refresh adds up to 17 ms. Repeat several times and use the median.",
  "The camera must be able to see the clock, so point it at this screen.",
];

/** "123 ms" / "1.2 s", or an explicit "not available" - a missing measurement is never shown as zero. */
export function ms(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "not available";
  return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`;
}

export function summaryText(s: Summary | null | undefined): string {
  return s ? `${ms(s.median)} (95%: ${ms(s.p95)}, max ${ms(s.max)})` : "not available";
}

/** The reader falls behind real time when this rises steadily; a small negative or positive number is just timing noise. */
export function driftText(d: number | null | undefined): string {
  if (d === null || d === undefined) return "not available (no usable stream timestamps yet)";
  const a = Math.abs(d);
  return a < 0.5 ? `${d.toFixed(2)} s (keeping pace)` : d > 0 ? `+${d.toFixed(2)} s (falling behind real time)` : `${d.toFixed(2)} s (timestamps run ahead of the clock)`;
}

export function gapsText(g: { longest_s: number; stalls: number; stall_over_s: number; window_s: number } | null | undefined): string {
  return g ? `longest ${g.longest_s.toFixed(2)} s, ${g.stalls} stall${g.stalls === 1 ? "" : "s"} over ${g.stall_over_s} s in the last ${g.window_s} s` : "not available";
}
