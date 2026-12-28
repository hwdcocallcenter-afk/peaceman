import assert from "node:assert/strict";
import { test } from "node:test";
import { describeCamera, type CameraLike } from "../src/cameraState.ts";
import { formatInZone, fullTime, parseUtc, setDisplayTimezone, utcText, fmtTime } from "../src/timefmt.ts";

const LABEL = { normal: "Registered person recognised", cross_branch: "Cross-site warning", technical: "Technical" };
const base: CameraLike = {
  code: "CAM-01", name: "Main Gate", district: "Hodan", branch: { name: "Riverside Campus" }, source_state: "VIDEO DEMO",
  source_message: "Simulated or prerecorded footage. This is not a real CCTV feed.", source_type: "simulated",
  last_frame_at: null, last_error: null, reconnecting: false, reconnect_attempts: 0, last_event: null,
};
const fmt = (s: string) => formatInZone(s, "UTC");

test("stored UTC instants are formatted in the configured zone with the zone name, never reinterpreted", () => {
  assert.match(formatInZone("2026-10-25T06:30:15Z", "UTC"), /25 Oct 2026, 06:30:15 UTC/);
  const mog = formatInZone("2026-10-25T06:30:15Z", "Africa/Mogadishu");
  assert.match(mog, /09:30:15/);
  assert.match(mog, /\+3|EAT/);
  assert.equal(utcText("2026-10-25T06:30:15Z"), "2026-10-25 06:30:15 UTC");
  assert.equal(parseUtc("2026-10-25T06:30:15").toISOString(), "2026-10-25T06:30:15.000Z"); // no zone => UTC, not browser-local
  assert.equal(parseUtc("2026-10-25T06:30:15.123456Z").getUTCHours(), 6);
});

test("fmtTime follows the configured zone and fullTime always adds the UTC value", () => {
  setDisplayTimezone("Africa/Mogadishu");
  assert.match(fmtTime("2026-10-25T06:30:15Z"), /09:30:15/);
  assert.match(fullTime("2026-10-25T06:30:15Z"), /09:30:15.*\(2026-10-25 06:30:15 UTC\)/);
  setDisplayTimezone("UTC");
  assert.match(fmtTime("2026-10-25T06:30:15Z"), /06:30:15 UTC/);
});

test("generated and prerecorded footage is never presented as live", () => {
  for (const type of ["simulated", "video_file"]) {
    const d = describeCamera({ ...base, source_type: type }, LABEL, fmt);
    assert.equal(d.state, "VIDEO DEMO");
    assert.equal(d.isLive, false);
    assert.equal(d.badge, "demo");
    assert.match(d.connection, /no camera connection/);
    assert.match(d.lastFrame, /n\/a/); // no invented last-frame time
  }
});

test("a camera with no source shows UNCONFIGURED with a clear message", () => {
  const d = describeCamera({ ...base, source_type: "none", source_state: "UNCONFIGURED", source_message: "No camera source is configured for this channel. Nothing is being monitored." }, LABEL, fmt);
  assert.equal(d.state, "UNCONFIGURED");
  assert.equal(d.isLive, false);
  assert.match(d.connection, /No camera source is configured/);
  assert.equal(d.lastFrame, "n/a (no source)");
});

test("a real source that is not delivering shows DISCONNECTED with the real error and reconnect state", () => {
  const d = describeCamera({ ...base, source_type: "local_device", source_state: "DISCONNECTED", source_message: "The USB camera is not delivering frames.",
    last_error: "USB camera device 1 could not be opened", reconnecting: true, reconnect_attempts: 3, last_frame_at: "2026-10-25T06:30:15Z" }, LABEL, fmt);
  assert.equal(d.state, "DISCONNECTED");
  assert.equal(d.isLive, false);
  assert.match(d.connection, /device 1 could not be opened.*Reconnecting \(attempt 3\)/);
  assert.match(d.lastFrame, /06:30:15/);
});

test("a delivering real source is LIVE and the card carries district, site, last frame and latest event", () => {
  const d = describeCamera({ ...base, source_type: "ip", source_state: "LIVE", last_frame_at: "2026-10-25T06:30:15Z",
    last_event: { outcome: "normal", ts: "2026-10-25T06:29:00Z" } }, LABEL, fmt);
  assert.deepEqual([d.state, d.isLive, d.badge, d.connection], ["LIVE", true, "online", "Connected"]);
  assert.deepEqual([d.title, d.district, d.site], ["CAM-01 Main Gate", "Hodan", "Riverside Campus"]);
  assert.match(d.lastFrame, /06:30:15 UTC/);
  assert.match(d.latestEvent, /Registered person recognised at .*06:29:00 UTC/);
  assert.equal(describeCamera({ ...base, district: null }, LABEL, fmt).district, "district not set");
  assert.equal(describeCamera(base, LABEL, fmt).latestEvent, "no event yet");
});

import { framePollDelay } from "../src/cameraState.ts";

test("camera pictures are polled with short requests and back off when the page is hidden or the camera errors", () => {
  assert.equal(framePollDelay(true, false), 600);
  assert.equal(framePollDelay(false, false), 3000);
  assert.equal(framePollDelay(true, true), 4000);
});

import { describeAlert, type AlertLike } from "../src/alertView.ts";

const fmtMog = (iso: string) => formatInZone(iso, "Africa/Mogadishu");
const alert = (over: Partial<AlertLike> = {}, ev: Partial<AlertLike["event"]> = {}): AlertLike => ({
  kind: "cross_branch", status: "pending", reviewer: null, reviewed_at: null,
  event: {
    ts: "2026-10-25T06:30:15Z", similarity: 0.8123, rule_name: null,
    student: { full_name: "Ava Thornton", student_code: "DEMO-1001", registered_district: "Hodan" },
    registered_branch: { name: "Riverside Campus" }, observed_branch: { name: "Hillcrest Campus" },
    camera: { code: "CAM-02", name: "East Corridor", district: "Cabdicasiis" }, ...ev,
  }, ...over,
});

test("an alert keeps who was matched apart from where the camera is, with the time in Africa/Mogadishu", () => {
  const v = describeAlert(alert(), fmtMog);
  assert.deepEqual(v.registered, { name: "Ava Thornton", id: "DEMO-1001", site: "Riverside Campus", district: "Hodan", registeredAt: null });
  assert.equal(v.observed.camera, "CAM-02 East Corridor");
  assert.equal(v.observed.district, "Cabdicasiis"); // the camera's district is not the person's district
  assert.equal(v.observed.site, "Hillcrest Campus");
  assert.match(v.observed.time, /09:30:15/); // 06:30:15 UTC is 09:30:15 in Mogadishu
  assert.equal(v.score, "0.812");
});

test("a cross-site match is provisional and pending human review, never presented as confirmed", () => {
  const v = describeAlert(alert(), fmtMog);
  assert.equal(v.crossSite, true);
  assert.equal(v.status, "provisional");
  assert.equal(v.pendingReview, true);
  assert.match(v.label, /Provisional cross-site match: pending human review.*not a confirmed identity/);
  for (const s of ["acknowledged", "reviewed", "escalated", "resolved"]) assert.equal(describeAlert(alert({ status: s }), fmtMog).status, "provisional");
});

test("only a person's confirmation makes a match confirmed; dismissal or false positive rejects it", () => {
  const ok = describeAlert(alert({ status: "confirmed", reviewer: "admin", reviewed_at: "2026-10-25T07:00:00Z" }), fmtMog);
  assert.equal(ok.status, "confirmed");
  assert.equal(ok.pendingReview, false);
  assert.match(ok.label, /Confirmed by admin at .*10:00:00/);
  for (const s of ["dismissed", "false_positive"]) assert.equal(describeAlert(alert({ status: s, reviewer: "admin" }), fmtMog).status, "rejected");
});

test("a same-site match is still provisional, and a missing registered district is reported as not recorded", () => {
  const v = describeAlert(alert({ kind: "recognition" }, { observed_branch: { name: "Riverside Campus" },
    student: { full_name: "Ava Thornton", student_code: "DEMO-1001", registered_district: null } }), fmtMog);
  assert.equal(v.crossSite, false);
  assert.match(v.label, /^Provisional match: pending human review/);
  assert.equal(v.registered?.district, "not recorded"); // never invented
});

test("an unidentified face names nobody and shows no score", () => {
  const v = describeAlert(alert({ kind: "unrecognized" }, { student: null, registered_branch: null, similarity: null }), fmtMog);
  assert.equal(v.registered, null);
  assert.equal(v.status, "none");
  assert.equal(v.score, null);
  assert.equal(v.label, "No registered person was identified.");
  assert.equal(v.pendingReview, false);
});

import { UI, evidenceCaption, pickText, statusWord, type AlertMessage, type EvidenceInfo, type MatchStatus } from "../src/alertText.ts";

const fmtM = (iso: string) => formatInZone(iso, "Africa/Mogadishu");
const info = (over: Partial<EvidenceInfo> = {}): EvidenceInfo => ({
  available: false, expected: true, captured_at: null, source: null, camera_id: 5, camera_code: "CAM-05", camera_name: "Local Webcam (Demo)",
  camera_district: "Heliwaa", label: null, reason_code: null, reason: null, ...over,
});
const msg: AlertMessage = {
  so: { headline: "So headline", location: "So location", time: "So time" }, en: { headline: "En headline", location: "En location", time: "En time" },
  state: "pending", time_local: "2026-10-25 09:30:15", timezone: "Africa/Mogadishu",
};

test("Somali is the default wording and English stays available as a fallback", () => {
  assert.equal(pickText(msg, "so").headline, "So headline");
  assert.equal(pickText(msg, "en").headline, "En headline");
});

test("match status words come from the server and are shown as given in each language", () => {
  const sugaya: MatchStatus = { code: "pending", so: "sugaya xaqiijin", en: "awaiting verification" };
  const done: MatchStatus = { code: "confirmed", so: "la xaqiijiyey", en: "confirmed" };
  const no: MatchStatus = { code: "rejected", so: "la diiday", en: "rejected" };
  assert.deepEqual([statusWord(sugaya, "so"), statusWord(done, "so"), statusWord(no, "so")], ["sugaya xaqiijin", "la xaqiijiyey", "la diiday"]);
  assert.equal(statusWord(done, "en"), "confirmed");
});

test("review buttons and section titles are Somali with English fallbacks", () => {
  assert.equal(UI.confirm.so, "Xaqiiji");
  assert.equal(UI.reject.so, "Diid");
  assert.equal(UI.latest.so, "Dhacdooyinkii u dambeeyey");
  assert.equal(UI.confirm.en, "Confirm");
  assert.match(UI.reasonLabel.so, /Sabab qoran/);
});

test("a real camera snapshot is labelled LIVE with its capture time in Mogadishu", () => {
  const c = evidenceCaption(info({ available: true, source: "live", captured_at: "2026-10-25T06:30:15Z",
    label: { so: "Sawir dhab ah oo laga qabtay kaamirada (LIVE)", en: "Real snapshot captured from the camera (LIVE)" } }), "so", fmtM);
  assert.equal(c.kind, "live");
  assert.match(c.text, /Sawir dhab ah/);
  assert.match(c.detail, /09:30:15/);
});

test("demo footage and manual test images are never captioned as real camera snapshots", () => {
  const demo = evidenceCaption(info({ available: true, source: "demo", captured_at: "2026-10-25T06:30:15Z",
    label: { so: "Sawir ka yimid muuqaal tijaabo (VIDEO DEMO); ma aha kaamiro dhab ah", en: "Snapshot from demo footage (VIDEO DEMO); not a real camera" } }), "en", fmtM);
  assert.equal(demo.kind, "demo");
  assert.match(demo.text, /VIDEO DEMO.*not a real camera/);
  const manual = evidenceCaption(info({ available: true, source: "manual", captured_at: "2026-10-25T06:30:15Z",
    label: { so: "Sawir tijaabo oo gacanta lagu soo gudbiyey; ma aha sawir kaamiro", en: "Manually submitted test image; not a camera snapshot" } }), "so", fmtM);
  assert.equal(manual.kind, "manual");
  assert.match(manual.text, /ma aha sawir kaamiro/);
});

test("a missing snapshot says Sawir lama helin with the real reason, and a camera failure shows nothing", () => {
  const missing = evidenceCaption(info({ label: { so: "Sawir lama helin", en: "No snapshot available" },
    reason_code: "disabled", reason: { so: "kaydinka sawirada dhacdooyinka waa la damiyey", en: "snapshot storage is switched off" } }), "so", fmtM);
  assert.deepEqual([missing.kind, missing.text, missing.detail], ["missing", "Sawir lama helin", "kaydinka sawirada dhacdooyinka waa la damiyey"]);
  assert.equal(evidenceCaption(info({ expected: false }), "so", fmtM).kind, "none");
});

import { ARCHIVE_STATUS, PAGE_LABEL, sourceBadge } from "../src/alertText.ts";

test("archive cards label LIVE, VIDEO DEMO and MANUAL, and only LIVE counts as real CCTV evidence", () => {
  assert.deepEqual(sourceBadge("live"), { text: "LIVE", kind: "live", realCctv: true });
  assert.deepEqual(sourceBadge("demo"), { text: "VIDEO DEMO", kind: "demo", realCctv: false });
  assert.deepEqual(sourceBadge("manual"), { text: "MANUAL", kind: "manual", realCctv: false });
  assert.deepEqual(sourceBadge(null), { text: "", kind: "none", realCctv: false });
});

test("archive review-status filter offers the Somali status words with English fallbacks", () => {
  const byValue = Object.fromEntries(ARCHIVE_STATUS.map((s) => [s.value, s]));
  assert.equal(byValue.pending.so, "sugaya xaqiijin");
  assert.equal(byValue.confirmed.so, "la xaqiijiyey");
  assert.equal(byValue.rejected.so, "la diiday");
  assert.equal(byValue.none.en, "not identified");
  assert.equal(byValue[""].so, "Dhammaan");
});

test("pagination label never shows page 0 of 0", () => {
  assert.equal(PAGE_LABEL(2, 5, 113), "113 · 2/5");
  assert.equal(PAGE_LABEL(1, 0, 0), "0 · 1/1");
});

