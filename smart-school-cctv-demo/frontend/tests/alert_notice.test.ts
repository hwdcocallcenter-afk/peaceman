import test from "node:test";
import assert from "node:assert/strict";
import { addNotice, noticeFromAlert, noticeFromLive, shouldRing } from "../src/alertNotice.ts";

const ev = (over: Record<string, unknown> = {}) => ({
  id: 7, ts: "2026-10-26T05:30:00Z", outcome: "cross_branch", similarity: 0.64, input_source: "live", detail: "", rule_name: null, priority: "normal",
  has_evidence: false, severity: "medium", camera: { id: 2, code: "CAM-02", name: "East Corridor", district: null },
  observed_branch: { id: 2, name: "Hillcrest Campus" }, registered_branch: { id: 1, name: "Riverside Campus" },
  student: { id: 1, student_code: "DEMO-1001", full_name: "Ava Thornton", registered_district: null, registered_at: null }, ...over,
});
const live = (event: Record<string, unknown>, alert_id: number | null = 66) => ({ type: "event", event, alert_id }) as never;

test("a cross-site alert about a registered person becomes a notice with type, camera, site, time and severity", () => {
  const n = noticeFromLive(live(ev()))!;
  assert.deepEqual([n.id, n.title, n.severity, n.camera, n.site, n.ts], [66, "Cross-site warning", "medium", "CAM-02 East Corridor", "Hillcrest Campus", "2026-10-26T05:30:00Z"]);
  assert.equal(noticeFromLive(live(ev({ outcome: "normal", severity: "low" })))!.title, "Registered person recognised");
  assert.equal(noticeFromLive(live(ev({ outcome: "rule_match", priority: "high", severity: "high" })))!.severity, "high");
});

test("unknown faces, camera events, sample rows and events without an alert are never announced", () => {
  assert.equal(noticeFromLive(live(ev({ outcome: "unrecognized", student: null }))), null);       // unknown is not suspicious
  assert.equal(noticeFromLive(live(ev({ outcome: "unrecognized" }), 5)), null);                   // even if an alert row exists
  assert.equal(noticeFromLive(live(ev({ outcome: "technical", student: null }), null)), null);
  assert.equal(noticeFromLive(live(ev({ input_source: "sample" }))), null);
  assert.equal(noticeFromLive(live(ev(), null)), null);                                           // deduplicated: no alert was raised
  assert.equal(noticeFromLive({ type: "alert_update", alert_id: 66 } as never), null);
});

test("catch-up alerts from the API become the same notices", () => {
  const a = { id: 70, kind: "cross_branch", status: "pending", event: ev({ id: 9 }) } as never;
  assert.equal(noticeFromAlert(a)!.id, 70);
  assert.equal(noticeFromAlert({ id: 71, kind: "unrecognized", status: "pending", event: ev({ outcome: "unrecognized", student: null }) } as never), null);
});

test("the same alert is announced once, however many times it arrives", () => {
  const seen = new Set<number>();
  const n = noticeFromLive(live(ev()))!;
  const first = addNotice([], n, seen);
  assert.equal(first.isNew, true);
  const again = addNotice(first.list, n, seen);  // e.g. delivered by the live stream and again by the catch-up
  assert.equal(again.isNew, false);
  assert.deepEqual(again.list.map((x) => x.id), [66]);
});

test("at most five notices stay on screen, newest kept", () => {
  const seen = new Set<number>();
  let list: ReturnType<typeof addNotice>["list"] = [];
  for (let i = 1; i <= 7; i++) list = addNotice(list, { ...noticeFromLive(live(ev(), i))! }, seen).list;
  assert.deepEqual(list.map((x) => x.id), [3, 4, 5, 6, 7]);
});

test("sound: one per new alert, silent when muted, and bursts share one sound", () => {
  const base = { isNew: true, soundOn: true, now: 10_000, lastRing: 0 };
  assert.equal(shouldRing(base), true);
  assert.equal(shouldRing({ ...base, isNew: false }), false);              // duplicate alert
  assert.equal(shouldRing({ ...base, soundOn: false }), false);            // muted
  assert.equal(shouldRing({ ...base, lastRing: 9_000 }), false);           // 1 s after the last beep: same burst
  assert.equal(shouldRing({ ...base, lastRing: 8_000 }), false);           // 2 s later: still the same burst (5 s grouping)
  assert.equal(shouldRing({ ...base, lastRing: 4_000 }), true);            // 6 s later: a new sound
});
