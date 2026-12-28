import test from "node:test";
import assert from "node:assert/strict";
import { driftText, formatClock, gapsText, latencyFromReadings, ms, parseClockReading, summaryText } from "../src/latencyCheck.ts";

test("the clock shows seconds and milliseconds of the current minute", () => {
  assert.equal(formatClock(0), "00.000");
  assert.equal(formatClock(12345), "12.345");
  assert.equal(formatClock(59999), "59.999");
  assert.equal(formatClock(60000 + 7005), "07.005");  // wraps every minute
  assert.equal(formatClock(-1), "59.999");
});

test("a typed reading must look like a clock reading", () => {
  assert.equal(parseClockReading("12.345"), 12345);
  assert.equal(parseClockReading(" 7 "), 7000);
  assert.equal(parseClockReading("07,5"), 7500);
  for (const bad of ["", "abc", "60", "12.3456", "-1", "1:23.4", "99.9"]) assert.equal(parseClockReading(bad), null, bad);
});

test("the delay is the frozen clock minus the clock in the picture, across the minute wrap", () => {
  assert.deepEqual(latencyFromReadings(12900, 12345), { ms: 555, problem: null });
  assert.deepEqual(latencyFromReadings(60000 * 5 + 100, 59900), { ms: 200, problem: null });  // clock wrapped between the picture and now
  assert.equal(latencyFromReadings(1000, null).ms, null);
  assert.match(latencyFromReadings(1000, null).problem!, /Type the seconds/);
  assert.match(latencyFromReadings(40000, 5000).problem!, /more than 30 s/);  // a misread digit is refused, not reported
  assert.equal(latencyFromReadings(5000, 5000).ms, 0);
});

test("a missing measurement says 'not available' and is never shown as zero", () => {
  assert.equal(ms(null), "not available");
  assert.equal(ms(undefined), "not available");
  assert.equal(ms(0), "0 ms");
  assert.equal(ms(46.4), "46 ms");
  assert.equal(ms(1250), "1.3 s");
  assert.equal(summaryText(null), "not available");
  assert.equal(summaryText({ n: 10, median: 44, p95: 120, max: 300 }), "44 ms (95%: 120 ms, max 300 ms)");
  assert.match(driftText(null), /not available/);
  assert.match(driftText(0.2), /keeping pace/);
  assert.match(driftText(3.1), /falling behind/);
  assert.match(driftText(-1.2), /timestamps run ahead/);
  assert.equal(gapsText(null), "not available");
  assert.equal(gapsText({ longest_s: 1.19, stalls: 2, stall_over_s: 0.5, window_s: 60 }), "longest 1.19 s, 2 stalls over 0.5 s in the last 60 s");
  assert.match(gapsText({ longest_s: 0.1, stalls: 1, stall_over_s: 0.5, window_s: 60 }), /1 stall over/);
});
