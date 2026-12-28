// Decides WHAT counts as a new alert worth announcing and WHEN to make a sound. Pure, so it is tested without a browser.
// Only alerts about identified, registered people are announced. Unknown faces, camera (technical) events and seeded sample
// rows never are: an unknown face is not suspicious just because it is unknown.
import type { AlertRec, LiveMsg } from "./api";

export type Severity = "high" | "medium" | "low";
export interface AlertNotice { id: number; kind: string; severity: Severity; title: string; camera: string; site: string; ts: string; person: string | null; personId: number | null; district: string | null; districtVerified: boolean }

export const KIND_TITLE: Record<string, string> = { recognition: "Registered person recognised", cross_branch: "Cross-site warning", rule_match: "Rule triggered" };
const OUTCOME_KIND: Record<string, string> = { normal: "recognition", cross_branch: "cross_branch", rule_match: "rule_match" };

type EventLike = NonNullable<LiveMsg["event"]>;

function build(id: number, kind: string, e: EventLike): AlertNotice | null {
  if (!KIND_TITLE[kind] || !e.student || e.input_source === "sample") return null;
  return {
    id, kind, title: KIND_TITLE[kind], severity: e.severity ?? (e.priority === "high" ? "high" : kind === "recognition" ? "low" : "medium"),
    camera: `${e.camera.code} ${e.camera.name}`, site: e.observed_branch.name, ts: e.ts, person: e.student.full_name, personId: e.student.id,
    district: e.camera.district ?? null, districtVerified: e.camera.district_verified === true,
  };
}

/** A live event message becomes a notice only if the server raised an alert for it AND it identified a registered person. */
export function noticeFromLive(msg: LiveMsg): AlertNotice | null {
  if (msg.type !== "event" || !msg.event || !msg.alert_id) return null;
  const kind = OUTCOME_KIND[msg.event.outcome];
  return kind ? build(msg.alert_id, kind, msg.event) : null;
}

export function noticeFromAlert(a: AlertRec): AlertNotice | null {
  return build(a.id, a.kind, a.event);
}

/** Adds a notice unless that alert id was already announced. Keeps the newest `max`. */
export function addNotice(list: AlertNotice[], n: AlertNotice, seen: Set<number>, max = 5): { list: AlertNotice[]; isNew: boolean } {
  if (seen.has(n.id)) return { list, isNew: false };
  seen.add(n.id);
  return { list: [...list, n].slice(-max), isNew: true };
}

/** "DHIID-DHIID": a low-high pair of tones, played twice. Times in seconds. */
export const ALERT_PATTERN: { hz: number; at: number; dur: number }[] = [
  { hz: 880, at: 0, dur: 0.16 }, { hz: 1320, at: 0.17, dur: 0.22 },
  { hz: 880, at: 0.6, dur: 0.16 }, { hz: 1320, at: 0.77, dur: 0.22 },
];

export const BURST_GAP_MS = 5000;     // alerts closer together than this share one sound
export const RING_WINDOW_MS = 60000;  // ...and at most RING_LIMIT sounds in any minute, however many alerts arrive
export const RING_LIMIT = 4;

/** One sound per new alert, never when muted or at volume 0; bursts share one sound and a flood is capped, so the alarm never
 *  turns into continuous noise. `recent` holds the times of earlier sounds (the caller keeps it). */
export function shouldRing(o: { isNew: boolean; soundOn: boolean; now: number; lastRing: number; minGapMs?: number; volume?: number; recent?: number[] }): boolean {
  if (!o.isNew || !o.soundOn || (o.volume ?? 100) <= 0) return false;
  if (o.now - o.lastRing < (o.minGapMs ?? BURST_GAP_MS)) return false;
  return (o.recent ?? []).filter((t) => o.now - t < RING_WINDOW_MS).length < RING_LIMIT;
}

/** Slider position (0-100) to a loudness gain. Hearing is roughly logarithmic, so the slider is squared: the middle of the
 *  slider sounds like the middle. Muted is always silent. */
export function volumeGain(volume: number, muted: boolean): number {
  if (muted || !Number.isFinite(volume)) return 0;
  const v = Math.min(100, Math.max(0, volume)) / 100;
  return Math.round(v * v * 0.9 * 1000) / 1000;
}
