import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { liveState, recorderCounts, recorderDetail, recorderLabel, recorderTone, relativeAge, type Connection } from "../src/recorderStatus.ts";

const src = (f: string) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
const NOW = Date.parse("2026-11-06T09:00:00Z");
const conn = (state: Connection["state"], extra: Partial<Connection> = {}): Connection =>
  ({ state, source: "probe", checked_at: "2026-11-06T08:59:20Z", last_success_at: null, consecutive_failures: 0, stale: false, message: "", ...extra });

test("a stored 'online' without a live answer is never shown as online", () => {
  assert.equal(liveState({ status: "online" }), "unknown");
  assert.equal(recorderLabel({ status: "online" }), "Status unknown");
  assert.equal(liveState({ status: "disabled" }), "disabled");
});

test("labels and tones follow the live state, with the reason for offline", () => {
  assert.equal(recorderLabel({ status: "online", connection: conn("online") }), "Online");
  assert.equal(recorderTone({ status: "online", connection: conn("online") }), "ok");
  assert.equal(recorderLabel({ status: "unreachable", connection: conn("unreachable") }), "Unreachable");
  assert.equal(recorderTone({ status: "unreachable", connection: conn("unreachable") }), "bad");
  assert.equal(recorderLabel({ status: "login_refused", connection: conn("offline") }), "Offline: login refused");
  assert.equal(recorderLabel({ status: "error", connection: conn("offline") }), "Offline: service error");
  assert.equal(recorderTone({ status: "unknown", connection: conn("unknown") }), "warn");
  assert.equal(recorderLabel({ status: "disabled", connection: conn("disabled") }), "Disconnected");
});

test("the detail line separates the live check from the last known (stored) value", () => {
  const d = { status: "unreachable", connection: conn("unreachable", { last_success_at: "2026-11-06T08:30:00Z", message: "no answer from 192.168.101.52 on ports 80 and 554" }) };
  assert.equal(recorderDetail(d, NOW), "checked 40 s ago · last success 30 min ago · no answer from 192.168.101.52 on ports 80 and 554");
  const u = { status: "unknown", connection: conn("unknown", { checked_at: null, source: "none", message: "Not checked since the server started." }),
    last_known: { status: "online", checked_at: "2026-11-01T09:20:22Z", source: "manual_check", message: "" } };
  assert.equal(recorderDetail(u, NOW), "no success since the server started · Not checked since the server started. · last known: online (manual check 4 d ago)");
});

test("'All online' only when every enabled recorder is live-online", () => {
  assert.equal(recorderCounts([{ status: "online", connection: conn("online") }]).text, "All online");
  assert.equal(recorderCounts([{ status: "online", connection: conn("online") }, { status: "unreachable", connection: conn("unreachable") }]).text, "1 unreachable");
  assert.equal(recorderCounts([{ status: "online" }]).text, "1 status unknown", "the old stored value alone does not count as online");
  assert.equal(recorderCounts([]).text, "None registered");
  assert.equal(recorderCounts([{ status: "disabled", connection: conn("disabled") }]).text, "1 disconnected");
});

test("ages read naturally", () => {
  assert.equal(relativeAge("2026-11-06T08:59:58Z", NOW), "just now");
  assert.equal(relativeAge("2026-11-06T08:59:20Z", NOW), "40 s ago");
  assert.equal(relativeAge("2026-11-06T06:00:00Z", NOW), "3 h ago");
});

test("every recorder status display uses the shared live-state helper, never the raw stored status", () => {
  const displays = ["pages/Dashboard.tsx", "pages/LiveView.tsx", "components/RecorderDetails.tsx", "pages/Playback.tsx", "components/RecorderStatusList.tsx", "dashboardVms.ts"];
  for (const f of displays) {
    const s = src(f);
    assert.match(s, /from "\.\.?\/recorderStatus(\.ts)?"/, `${f} imports the shared helper`);
    assert.doesNotMatch(s, /\b(d|device|rec|dev)\.status === "online"/, `${f} must not decide 'online' from the stored status`);
    assert.doesNotMatch(s, /\b(d|device|rec|dev)\.status !== "online"/, `${f} must not decide 'online' from the stored status`);
  }
  assert.match(src("pages/Health.tsx"), /<RecorderStatusList tick=\{tick\} \/>/, "Camera health lists recorder status");
  assert.match(src("pages/Cameras.tsx"), /<RecorderStatusList tick=\{tick\} onlyProblems \/>/, "the Cameras page warns about a recorder that is not online");
});

test("Recorder details shows a 'Not requested' section message as is when the server skipped the recorder", () => {
  const s = src("components/RecorderDetails.tsx");
  assert.match(s, /st\.skipped \? st\.error :/, "storage: the server's own sentence, without 'could not be read'");
  assert.match(s, /data\.schedules\[0\]\.skipped \? data\.schedules\[0\]\.error :/, "schedule: the same");
});
