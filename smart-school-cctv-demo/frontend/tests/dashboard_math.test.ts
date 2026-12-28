import test from "node:test";
import assert from "node:assert/strict";
import { donutArcs, hourlySeries, yTicks } from "../src/dashboardMath.ts";
import { todayInZone, zoneParts } from "../src/timefmt.ts";

test("hours and dates are read in the display zone, not the browser zone", () => {
  assert.deepEqual(zoneParts("2026-10-25T21:30:00Z", "Africa/Mogadishu"), { date: "2026-10-26", hour: 0 });
  assert.deepEqual(zoneParts("2026-10-25T14:10:00Z", "Africa/Mogadishu"), { date: "2026-10-25", hour: 17 });
  assert.equal(todayInZone("Africa/Mogadishu", 0, new Date("2026-10-25T21:30:00Z")), "2026-10-26");
  assert.equal(todayInZone("Africa/Mogadishu", 1, new Date("2026-10-25T21:30:00Z")), "2026-10-25");
});

test("hourly series counts only today's detections, skips camera events and never drops a real event", () => {
  const tz = "Africa/Mogadishu";
  const ev = (ts: string, outcome = "unrecognized") => ({ ...zoneParts(ts, tz), outcome });
  const s = hourlySeries([ev("2026-10-25T06:05:00Z"), ev("2026-10-25T06:50:00Z"), ev("2026-10-25T06:55:00Z", "technical"), ev("2026-10-24T06:05:00Z")], "2026-10-25");
  assert.equal(s.find((p) => p.hour === 9)?.count, 2);          // 06:xx UTC is 09:xx in Mogadishu
  assert.equal(s.reduce((a, p) => a + p.count, 0), 2);           // technical and yesterday's event are excluded
  assert.deepEqual([s[0].hour, s[s.length - 1].hour], [8, 18]);  // default axis
  const wide = hourlySeries([ev("2026-10-25T20:30:00Z"), ev("2026-10-25T02:10:00Z")], "2026-10-25"); // 23:30 and 05:10 local
  assert.deepEqual([wide[0].hour, wide[wide.length - 1].hour], [5, 23]);
  assert.equal(hourlySeries([], "2026-10-25").every((p) => p.count === 0), true);
});

test("y ticks are round and cover the largest value", () => {
  assert.deepEqual(yTicks(0), [0, 1, 2, 3, 4]);
  assert.deepEqual(yTicks(23), [0, 10, 20, 30]);
  const t = yTicks(137);
  assert.ok(t[t.length - 1] >= 137 && t[0] === 0);
});

test("donut arcs add up to the whole circle and drop empty slices", () => {
  const arcs = donutArcs([{ key: "a", value: 2 }, { key: "b", value: 0 }, { key: "c", value: 6 }], 40);
  assert.equal(arcs.length, 2);
  assert.ok(Math.abs(arcs.reduce((a, x) => a + x.dash, 0) - 2 * Math.PI * 40) < 1e-9);
  assert.equal(arcs[1].offset, -arcs[0].dash);
  assert.deepEqual(donutArcs([{ key: "a", value: 0 }], 40), []);
});
