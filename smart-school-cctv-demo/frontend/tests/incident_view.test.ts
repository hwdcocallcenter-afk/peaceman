import test from "node:test";
import assert from "node:assert/strict";
import { EVENT_LABEL, STATE_LABEL, duration, modeNote } from "../src/incidentView.ts";
import type { IncidentStatus } from "../src/incidentView.ts";

const st = (o: Partial<IncidentStatus> = {}): IncidentStatus => ({ mode: "observe_only", enabled: true, running: true, warming_up: false, sends_notifications: false, open_total: 0, open_by_kind: {}, ...o });

test("durations read naturally", () => {
  assert.equal(duration(45), "45 s");
  assert.equal(duration(600), "10 min");
  assert.equal(duration(2 * 3600 + 5 * 60), "2 h 5 min");
  assert.equal(duration(120), "2 min");
  assert.equal(duration(-5), "0 s");
});

test("the panel always says nothing is sent", () => {
  assert.match(modeNote(st()), /No SMS or email is sent/);
  assert.match(modeNote(st({ warming_up: true })), /not judging yet/);
  assert.match(modeNote(st({ enabled: false })), /switched off/);
  assert.equal(modeNote(null), "");
});

test("every state and event has wording", () => {
  for (const s of ["open", "recovering", "closed"] as const) assert.ok(STATE_LABEL[s][0]);
  for (const e of ["opened", "updated", "recovered", "reopened", "closed"]) assert.ok(EVENT_LABEL[e]);
});

import { groupIncidents, headlineText } from "../src/incidentView.ts";
import type { Incident } from "../src/incidentView.ts";

const inc = (id: number, o: Partial<Incident> = {}): Incident => ({ id, kind: "camera_disconnected", kind_label: "Camera disconnected", subject: `NV-${id}`, state: "open", opened_at: "2026-11-03T10:00:00Z", recovered_at: null,
  closed_at: null, flap_count: 0, duration_s: 60, summary: "", mode: "observe_only", would_notify_count: 0, notification_sent: false, ...o });

test("camera incidents inside a recorder outage are shown under it, the rest stay on their own", () => {
  const nvr = inc(9, { kind: "nvr_unreachable", subject: "Main NVR" });
  const rows = groupIncidents([inc(1, { parent_id: 9, covered_by_parent: true }), inc(2, { parent_id: 9, covered_by_parent: true }), inc(3), nvr]);
  assert.deepEqual(rows.map((r) => [r.incident.id, r.children.map((c) => c.id)]), [[3, []], [9, [1, 2]]]);
});

test("a camera incident stays a row of its own when its outage is closed, not listed, or it is not covered", () => {
  const rows = groupIncidents([inc(1, { parent_id: 9, covered_by_parent: false }), inc(2, { parent_id: 77, covered_by_parent: true })]);
  assert.deepEqual(rows.map((r) => r.incident.id), [1, 2]);
  assert.ok(rows.every((r) => r.children.length === 0));
});

test("the headline counts an outage once and says how many cameras it covers", () => {
  const st = (o: object) => ({ mode: "observe_only", enabled: true, running: true, warming_up: false, sends_notifications: false, open_total: 0, open_by_kind: {}, ...o });
  assert.equal(headlineText(st({ open_total: 1, correlated_cameras: 4, open_raw_total: 5 })), "1 open incident, 4 cameras affected by a recorder outage");
  assert.equal(headlineText(st({ open_total: 3 })), "3 open incidents");
  assert.equal(headlineText(st({})), "");
  assert.equal(headlineText(null), "");
});
