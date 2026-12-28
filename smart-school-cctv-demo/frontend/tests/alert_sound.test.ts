import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ALERT_PATTERN, BURST_GAP_MS, RING_LIMIT, RING_WINDOW_MS, shouldRing, volumeGain } from "../src/alertNotice.ts";

test("the alert is a two-tone DHIID-DHIID: a low-high pair, played twice", () => {
  assert.equal(ALERT_PATTERN.length, 4);
  const [a, b, c, d] = ALERT_PATTERN;
  assert.ok(a.hz < b.hz && c.hz === a.hz && d.hz === b.hz);   // two tones, the same pair twice
  assert.ok(c.at - (b.at + b.dur) >= 0.15);                   // an audible pause between the two "DHIID"s
  assert.ok(ALERT_PATTERN.every((n, i) => i === 0 || n.at >= ALERT_PATTERN[i - 1].at + ALERT_PATTERN[i - 1].dur - 1e-9)); // no overlap
});

test("volume: muted and 0 are silent, the slider maps monotonically, out-of-range values are clamped", () => {
  assert.equal(volumeGain(80, true), 0);
  assert.equal(volumeGain(0, false), 0);
  assert.equal(volumeGain(Number.NaN, false), 0);
  const g = [10, 25, 50, 75, 100].map((v) => volumeGain(v, false));
  assert.ok(g.every((x, i) => i === 0 || x > g[i - 1]));
  assert.equal(volumeGain(100, false), 0.9);                     // headroom below full scale; the compressor prevents clipping
  assert.equal(volumeGain(500, false), volumeGain(100, false));
  assert.equal(volumeGain(-5, false), 0);
  assert.ok(volumeGain(50, false) < volumeGain(100, false) / 2); // perceptual curve: the middle of the slider sounds like the middle
});

test("volume 0 or muted never rings, even for a new alert", () => {
  const base = { isNew: true, soundOn: true, now: 100_000, lastRing: -1e9 };
  assert.equal(shouldRing({ ...base, volume: 0 }), false);
  assert.equal(shouldRing({ ...base, soundOn: false, volume: 100 }), false);
  assert.equal(shouldRing({ ...base, volume: 40 }), true);
});

test("a flood of alerts is capped: at most RING_LIMIT sounds a minute, then quiet until the window passes", () => {
  const recent: number[] = [];
  let last = -1e9, rang = 0;
  for (let t = 0; t < RING_WINDOW_MS; t += 1000) {  // a new alert every second for a minute
    if (shouldRing({ isNew: true, soundOn: true, now: t, lastRing: last, recent })) { rang++; last = t; recent.push(t); }
  }
  assert.equal(rang, RING_LIMIT);
  assert.ok(RING_LIMIT * BURST_GAP_MS <= RING_WINDOW_MS);
  assert.equal(shouldRing({ isNew: true, soundOn: true, now: recent[0] + RING_WINDOW_MS + 1, lastRing: last, recent }), true); // later alerts sound again
});

const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const hook = readFileSync(new URL("../src/useAlerts.ts", import.meta.url), "utf8");

test("the controls are accessible: a labelled slider with a spoken value and a labelled mute toggle", () => {
  assert.match(app, /type="range"[\s\S]{0,200}aria-label="Alert volume"/);
  assert.match(app, /aria-valuetext=/);
  assert.match(app, /aria-label=\{alerts\.soundOn \? "Mute alert sound" : "Unmute alert sound"\}/);
  assert.match(app, /blocks sound until you click or press a key/);  // the autoplay rule is explained
  assert.match(app, /this computer's speakers only/);                 // no claim that the whole school can hear it
});

test("volume and mute are remembered per browser and every sound goes through the volume", () => {
  assert.match(hook, /localStorage\.setItem\(VOL/);
  assert.match(hook, /playAlert\(volumeGain\(volRef\.current, !soundRef\.current\)\)/);
  assert.doesNotMatch(hook, /playTwoBeeps/);
});
