import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { bars, clipProblem, dayRange, fmtBytes, localToUtc, monthGrid } from "../src/playbackView.ts";

const TZ = "Africa/Mogadishu";

test("local midnight in Mogadishu is 21:00 UTC the day before", () => {
  assert.equal(localToUtc("2026-10-31", 0, 0, TZ).toISOString(), "2026-10-30T21:00:00.000Z");
  const d = dayRange("2026-10-31", TZ);
  assert.equal(d.end.toISOString(), "2026-10-31T21:00:00.000Z");
});

test("day boundaries follow a DST zone too", () => {
  assert.equal(localToUtc("2026-07-01", 12, 0, "Europe/London").toISOString(), "2026-07-01T11:00:00.000Z");
  assert.equal(localToUtc("2026-01-01", 12, 0, "Europe/London").toISOString(), "2026-01-01T12:00:00.000Z");
});

test("timeline bars are clipped to the day and placed in percent", () => {
  const day = dayRange("2026-10-31", TZ);
  const b = bars([{ channel: 1, start: "2026-10-30T20:00:00Z", end: "2026-10-30T22:30:00Z", kind: "continuous", seconds: 9000 },
                  { channel: 1, start: "2026-10-31T09:00:00Z", end: "2026-10-31T09:00:00Z", kind: "motion", seconds: 0 }], day);
  assert.equal(b.length, 1);
  assert.equal(b[0].left, 0);
  assert.ok(Math.abs(b[0].width - (100 * 1.5) / 24) < 1e-9);
});

test("month grid starts on Monday and pads to whole weeks", () => {
  const g = monthGrid(2026, 10); // 1 Oct 2026 is a Thursday
  assert.equal(g.length % 7, 0);
  assert.deepEqual(g.slice(0, 4), [null, null, null, "2026-10-01"]);
  assert.equal(g.filter(Boolean).length, 31);
});

test("clip range problems are explained", () => {
  const p = [{ channel: 1, start: "2026-10-31T08:00:00Z", end: "2026-10-31T09:00:00Z", kind: "continuous", seconds: 3600 }];
  const s = new Date("2026-10-31T08:10:00Z");
  assert.equal(clipProblem(s, new Date("2026-10-31T08:20:00Z"), p), null);
  assert.match(clipProblem(s, new Date("2026-10-31T08:05:00Z"), p)!, /after the start/);
  assert.match(clipProblem(s, new Date("2026-10-31T09:00:00Z"), p)!, /at most 30 minutes/);
  assert.match(clipProblem(new Date("2026-10-31T10:00:00Z"), new Date("2026-10-31T10:05:00Z"), p)!, /no recording/);
});

test("sizes read plainly", () => { assert.equal(fmtBytes(1536), "1.5 KB"); assert.equal(fmtBytes(null), "-"); });

test("the playback page never claims hardware verification or browser playback of recorder streams", () => {
  const src = readFileSync(new URL("../src/pages/Playback.tsx", import.meta.url), "utf8");
  assert.ok(src.includes("not verified on real hardware"));
  assert.ok(!/production[- ]ready/i.test(src));
});
