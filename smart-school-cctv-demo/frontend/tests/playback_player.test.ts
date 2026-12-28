import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { MAX_PLAY_CHANNELS, SPEEDS, clockText, dayFraction, fractionTime, toggleChannel } from "../src/playbackView.ts";

const day = { start: new Date("2026-10-31T00:00:00Z"), end: new Date("2026-11-01T00:00:00Z") };

test("a time maps to its place in the day and back, and never leaves the day", () => {
  assert.equal(dayFraction("2026-10-31T12:00:00Z", day), 0.5);
  assert.equal(dayFraction("2026-10-30T12:00:00Z", day), 0);
  assert.equal(dayFraction("2026-11-02T12:00:00Z", day), 1);
  assert.equal(fractionTime(0.25, day).toISOString(), "2026-10-31T06:00:00.000Z");
  assert.equal(fractionTime(-3, day).toISOString(), day.start.toISOString());
  assert.equal(fractionTime(9, day).toISOString(), day.end.toISOString());
  const t = fractionTime(0.37, day);
  assert.ok(Math.abs(dayFraction(t.toISOString(), day) - 0.37) < 1e-9);
});

test("cameras for playback toggle, stay in order and never exceed the limit a recorder serves", () => {
  let sel: number[] = [];
  for (const c of [5, 2, 8]) sel = toggleChannel(sel, c);
  assert.deepEqual(sel, [2, 5, 8]);
  assert.deepEqual(toggleChannel(sel, 5), [2, 8]);
  let full: number[] = [];
  for (let c = 1; c <= 12; c++) full = toggleChannel(full, c);
  assert.equal(full.length, MAX_PLAY_CHANNELS);
  assert.deepEqual(full, [1, 2, 3, 4, 5, 6]);
});

test("the clock shows hours, minutes and seconds into the day", () => {
  assert.equal(clockText(0), "00:00:00");
  assert.equal(clockText(3_725_000), "01:02:05");
  assert.equal(clockText(-5), "00:00:00");
  assert.deepEqual(SPEEDS, [0.5, 1, 2, 4, 8], "the same speeds the server accepts");
});

test("the playback wall controls the whole group through the server and never holds a recorder login", () => {
  const src = readFileSync(new URL("../src/components/PlaybackPlayer.tsx", import.meta.url), "utf8");
  assert.match(src, /`\/nvr\/devices\/\$\{rid\}\/playback`, \{ method: "POST"/);
  assert.match(src, /`\/nvr\/playback\/\$\{gid\.current\}\/control`/);
  assert.match(src, /api\(`\/nvr\/playback\/\$\{id\}`, \{ method: "DELETE" \}\)/, "closing the player closes the server's streams");
  assert.match(src, /send\(\{ action: paused \? "play" : "pause" \}\)/);
  assert.match(src, /send\(\{ action: "speed", speed: SPEEDS\[i\] \}\)/);
  assert.match(src, /send\(\{ action: "seek", position: t\.toISOString\(\) \}\)/);
  assert.doesNotMatch(src, /password|rtsp:\/\//i, "no login and no recorder address in the browser");
  assert.match(src, /addEventListener\("pagehide", bye\)/, "reloading or closing the tab frees the recorder's streams at once");
  assert.match(src, /method: "DELETE", keepalive: true/);
});

test("the Playback page follows the SmartPSS Lite Playback screen: Device/Local panel, windows, timeline, one control bar", () => {
  const page = readFileSync(new URL("../src/pages/Playback.tsx", import.meta.url), "utf8");
  const wall = readFileSync(new URL("../src/components/PlaybackPlayer.tsx", import.meta.url), "utf8");
  // left panel, in SmartPSS order: Device / Local tabs, device tree with ticked channels, Record / Picture, Record Type, Stream Type, Time, Search
  assert.match(page, /> Device<\/button>[^]*?> Local<\/button>/);
  for (const label of ["Record Type:", "Stream Type:", "Time:", "Main Stream", "Search", "Record</label>", "Picture"]) assert.ok(page.includes(label), label);
  assert.match(page, /type="checkbox" checked=\{pick\.includes\(c\.channel\)\}/, "channels are ticked in a tree");
  assert.match(page, /All Records/);
  assert.match(page, /<PlaybackWall rid=\{Number\(rid\)\}/);
  assert.match(page, /supported\("browser_playback"\) !== false/, "hidden when the recorder says it cannot play");
  assert.match(page, /not verified on real hardware/, "never claims hardware verification");
  // the wall: windows with name bottom-left and time stamp top-right, timeline hours, the control bar of SmartPSS Table 3-2
  assert.match(wall, /className="pbx-stamp"/);
  assert.match(wall, /className="pbx-name"/);
  assert.match(wall, /\[2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22\]/);
  for (const t of ["Exported clips", "Time clip", "Snapshot", "Slower", "Stop", "Faster", "Full screen"]) assert.ok(wall.includes(`"${t}`) || wall.includes(t), t);
  assert.match(wall, /WALL_LAYOUTS: WallLayout\[\] = \[1, 4, 9, 16\]/);
  assert.match(wall, /onDoubleClick=\{\(\) => setMaxed\(maxed == null \? i : null\)\}/, "double-click maximises a window");
  const css = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
  assert.match(css, /\.pbx-side \{ width: 280px;/);
  assert.match(css, /\.pbx-track i \{[^}]*background: #14e61e;/, "recorded stretches are green, as in SmartPSS");
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  assert.match(app, /page === "playback" \? "main-live"/, "the page uses the full width");
});

test("the recording-list age reads plainly and never claims freshness it does not have", async () => {
  const { ageText, indexLine } = await import("../src/playbackView.ts");
  const now = Date.parse("2026-11-01T10:00:00Z");
  assert.equal(ageText(null, now), "never");
  assert.equal(ageText("2026-11-01T09:59:40Z", now), "just now");
  assert.equal(ageText("2026-11-01T09:57:00Z", now), "3 min ago");
  assert.equal(ageText("2026-11-01T07:00:00Z", now), "3 h ago");
  assert.equal(ageText("2026-10-28T10:00:00Z", now), "4 days ago");
  const st = (status: string, as_of: string | null = "2026-11-01T09:57:00Z") => ({ channel: 1, status, message: "", as_of, partial_days: [], clock_offset_s: null, clock_warning: false, periods: 3 });
  assert.deepEqual(indexLine(undefined, false, now), { tone: "muted", text: "Automatic discovery is off" });
  assert.match(indexLine(undefined, true, now).text, /Tick a channel/);
  assert.deepEqual(indexLine(st("ok"), true, now), { tone: "ok", text: "Up to date - updated 3 min ago" });
  assert.equal(indexLine(st("unreachable"), true, now).tone, "bad");
  assert.match(indexLine(st("unreachable"), true, now).text, /Recorder not reachable - updated 3 min ago/, "what is shown is labelled with when it was true");
  assert.equal(indexLine(st("stale"), true, now).tone, "warn");
  assert.equal(indexLine(st("never_scanned", null), true, now).text, "Not scanned yet");
  assert.equal(indexLine(st("no_recordings"), true, now).tone, "warn", "scanned, nothing found: not the same as not scanned");
  assert.equal(indexLine(st("unsupported_api"), true, now).tone, "bad");
});

test("the Playback page reads the index status, can switch discovery on and refresh, and marks incomplete days", () => {
  const page = readFileSync(new URL("../src/pages/Playback.tsx", import.meta.url), "utf8");
  assert.match(page, /api<ScanStatus>\(`\/nvr\/devices\/\$\{rid\}\/scan-status`\)/);
  assert.match(page, /json: \{ scan_enabled: !scan\.scan_enabled \}/);
  assert.match(page, /`\/nvr\/devices\/\$\{rid\}\/scan`, \{ method: "POST"/);
  assert.match(page, /aria-label="Recording list status"/);
  assert.match(page, /Discover recordings automatically/);
  assert.match(page, /Not verified on a real recorder yet/);
  assert.match(page, /partial\.includes\(d\) \? "partial" : ""/, "an incomplete day is marked in the calendar");
  assert.match(page, /The recorder has more recordings than could be listed/, "a truncated listing is never silent");
  assert.doesNotMatch(page, /password/i);
});
