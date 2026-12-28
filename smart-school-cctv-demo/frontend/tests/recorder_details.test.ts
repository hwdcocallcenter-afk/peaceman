import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { CRITICAL_AT, DAY_NAMES, WARN_AT, availableText, dayText, scheduleSummary, sectionText, storageBar } from "../src/recorderDetails.ts";

const src = (f: string) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");

test("the capacity bar warns at 85% and 95% and shows 'unknown' instead of an empty disk when nothing is reported", () => {
  assert.equal(WARN_AT, 85);
  assert.equal(CRITICAL_AT, 95);
  assert.deepEqual(storageBar({ used_percent: 25 }), { pct: 25, tone: "ok" });
  assert.equal(storageBar({ used_percent: 85 }).tone, "warn");
  assert.equal(storageBar({ used_percent: 94.9 }).tone, "warn");
  assert.equal(storageBar({ used_percent: 95 }).tone, "bad");
  assert.deepEqual(storageBar({ used_percent: null }), { pct: 0, tone: "muted" });
  assert.equal(storageBar({ used_percent: 140 }).pct, 100);
});

test("schedule cells and summaries are honest: an error is never shown as 'not scheduled'", () => {
  assert.equal(DAY_NAMES.length, 7);
  assert.equal(sectionText({ start: "00:00:00", end: "23:59:59", kinds: ["continuous"] }), "00:00-23:59 continuous");
  assert.equal(sectionText({ start: "08:00:00", end: "17:00:00", kinds: ["motion", "alarm"] }), "08:00-17:00 motion+alarm");
  assert.equal(dayText(undefined), "Not scheduled");
  assert.equal(dayText([]), "Not scheduled");
  assert.equal(dayText([{ start: "00:00:00", end: "12:00:00", kinds: [] }, { start: "13:00:00", end: "23:59:59", kinds: ["continuous"] }]), "00:00-12:00, 13:00-23:59 continuous");
  assert.deepEqual(scheduleSummary({ channel: 1, error: "The recorder returned no recording schedule for this channel." }), { tone: "bad", text: "The recorder returned no recording schedule for this channel." });
  assert.equal(scheduleSummary({ channel: 1, mode: "automatic", always: true, days: {} }).text, "Recording all day, every day");
  assert.equal(scheduleSummary({ channel: 1, mode: "stopped", always: true }).tone, "warn", "stopped wins over a schedule");
  assert.equal(scheduleSummary({ channel: 1, mode: "automatic", days: { "1": [], "2": [{ start: "08:00:00", end: "09:00:00", kinds: [] }] } }).text, "Scheduled on 2 of 7 days");
  assert.equal(scheduleSummary({ channel: 1, mode: "automatic", days: {} }).text, "No recording is scheduled");
});

test("availability is counted from the recording list and says 'none known' when there is nothing", () => {
  const idx = { channel: 1, status: "ok", message: "", as_of: null, partial_days: [], clock_offset_s: null, clock_warning: false, periods: 0 };
  assert.equal(availableText({ channel: 1, oldest: null, newest: null, days_with_recordings: 0, index: idx }), "None known");
  assert.equal(availableText({ channel: 1, oldest: "2026-10-30T06:00:00Z", newest: "2026-11-01T09:00:00Z", days_with_recordings: 1, index: idx }), "1 day with recordings");
  assert.equal(availableText({ channel: 1, oldest: "2026-10-30T06:00:00Z", newest: "2026-11-01T09:00:00Z", days_with_recordings: 3, index: idx }), "3 days with recordings");
});

test("the Details dialog has the three read-only tabs, honest states and the Configure action, and holds no credential", () => {
  const d = src("components/RecorderDetails.tsx");
  assert.match(d, /\["storage", "schedule", "recordings"\] as Tab\[\]/);
  assert.match(d, /`\/nvr\/devices\/\$\{device\.id\}\/recording-status`/);
  assert.match(d, /Reading the recorder\.\.\./, "loading state");
  assert.match(d, /Storage is not available: /, "unsupported or failed storage");
  assert.match(d, /The recorder's schedule could not be read: /, "every channel failed");
  assert.match(d, /Not available: \{s\.error\}/, "one channel failed");
  assert.match(d, /Read only\./);
  assert.match(d, /incomplete/, "partial days are named");
  assert.match(d, /Automatic discovery is off for this recorder/);
  assert.match(d, /Configure on the recorder/);
  assert.match(d, /window\.open\(r\.url, "_blank", "noopener,noreferrer"\)/);
  assert.doesNotMatch(d, /password|method: "PUT", json: \{ schedule|setConfig|TimeSection/i, "nothing here writes a schedule or holds a login");
  assert.match(d, /device configuration dialogs/i, "documented reference");
});

test("the Devices panel offers Details and the recorder's web page, and the Playback page is untouched by them", () => {
  const lv = src("pages/LiveView.tsx");
  assert.match(lv, /<RecorderDetails device=\{details\}/);
  assert.match(lv, /Icon name="settings" size=\{14\} \/> Details/);
  assert.match(lv, /`\/nvr\/devices\/\$\{d\.id\}\/configure-url`/);
  const pb = src("pages/Playback.tsx");
  assert.doesNotMatch(pb, /RecorderDetails|configure-url/, "the Playback layout was not changed for this step");
});
