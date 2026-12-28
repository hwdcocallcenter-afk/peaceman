import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { alarmQueue, bytesText, camerasOnline, eventLine, gridCameras, gridCols, healthOverall, initials, rateText, recognitionRows, recorderSummary, storageSummary } from "../src/dashboardVms.ts";
import type { AlertLite, CamLite, EventLite, RecorderLite, StorageRow } from "../src/dashboardVms.ts";

const src = (f: string) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
const cam = (id: number, state: CamLite["source_state"], type = "ip"): CamLite => ({ id, code: `CAM-0${id}`, name: `Cam ${id}`, source_type: type, source_state: state, last_frame_at: null, last_error_at: null });
// The server now sends the LIVE state in `connection` (recorder_monitor); this builder sends it as the server would for each status.
const LIVE: Record<string, "online" | "unreachable" | "offline" | "unknown" | "disabled"> = { online: "online", unreachable: "unreachable", login_refused: "offline", error: "offline", unknown: "unknown", disabled: "disabled" };
const conn = (status: string) => ({ state: LIVE[status] ?? "unknown", source: "probe" as const, checked_at: "2026-11-01T03:00:00Z", last_success_at: null, consecutive_failures: 0, stale: false, message: "" });
const rec = (id: number, status: string, channels: [number, string][] = []): RecorderLite => ({ id, name: `NVR-${id}`, host: `10.0.0.${id}`, status, connection: conn(status), channel_count: channels.length, channels: channels.map(([channel, state]) => ({ channel, state })) });
const disk = (id: number, pct: number | null, free = 1000): StorageRow => ({ id, name: `NVR-${id}`, status: "online", error: null, as_of: 1, storage: pct == null ? null : { used_percent: pct, free_bytes: free } });
const alert = (id: number, kind: string, extra: Partial<AlertLite["event"]> = {}, status = "pending"): AlertLite => ({ id, kind, status, created_at: "2026-11-01T03:00:00Z",
  event: { priority: "normal", rule_name: null, camera: { code: "CAM-01", name: "Gate" }, student: null, outcome: kind, ...extra } });

test("cameras online counts only LIVE sources; demo footage and unconfigured channels are never counted as cameras", () => {
  const r = camerasOnline([cam(1, "LIVE"), cam(2, "LIVE"), cam(3, "DISCONNECTED"), cam(4, "VIDEO DEMO"), cam(5, "UNCONFIGURED")]);
  assert.deepEqual(r, { online: 2, total: 4, demo: 1, pct: 50 });
  assert.equal(camerasOnline([]).pct, null, "no camera: no percentage");
});

test("recorders and channels come from what the recorder reported; an unreachable recorder contributes no online channels", () => {
  const s = recorderSummary([rec(1, "online", [[1, "online"], [2, "online"], [3, "empty"], [4, "offline"]]), rec(2, "unreachable", [[1, "online"]])]);
  assert.deepEqual(s, { count: 2, offline: 1, channelsOnline: 2, channelsTotal: 4, text: "1 unreachable" });
});

test("storage: the fullest recorder decides, unknown stays unknown", () => {
  assert.deepEqual(storageSummary([]), { pct: null, level: "unknown", freeBytes: null, reported: 0, of: 0 });
  assert.equal(storageSummary([disk(1, null)]).level, "unknown");
  const s = storageSummary([disk(1, 20, 800), disk(2, 96, 40)]);
  assert.equal(s.pct, 96); assert.equal(s.level, "critical"); assert.equal(s.freeBytes, 40);
  assert.equal(storageSummary([disk(1, 85)]).level, "warning");
  assert.equal(storageSummary([disk(1, 84.9)]).level, "ok");
});

test("an unidentified face is never a problem: it gets no severity and never raises the health level", () => {
  const q = alarmQueue({ cams: [], recorders: [], storage: [], alerts: [alert(1, "unrecognized")] });
  assert.equal(q.length, 1); assert.equal(q[0].tone, "info"); assert.match(q[0].title, /Unidentified face, for review/);
  assert.equal(healthOverall({ queue: q, liveConnected: true }).level, "normal");
  assert.doesNotMatch(JSON.stringify(q), /suspicious|critical|warning/i);
});

test("the alarm queue lists real problems by severity, then newest, and skips handled alerts and idle webcams", () => {
  const q = alarmQueue({
    cams: [cam(1, "DISCONNECTED"), cam(2, "DISCONNECTED", "webcam"), cam(3, "LIVE")], recorders: [rec(1, "online"), rec(2, "unreachable"), rec(3, "disabled")],
    storage: [disk(1, 96), disk(2, 88)], alerts: [alert(5, "cross_branch"), alert(6, "rule_match", { priority: "high", rule_name: "Watch A" }), alert(7, "cross_branch", {}, "reviewed")],
  });
  assert.deepEqual(q.map((x) => x.key), ["disk-1", "alert-6", "cam-1", "nvr-2", "nvr-3", "disk-2", "alert-5"].sort((a, b) => q.findIndex((x) => x.key === a) - q.findIndex((x) => x.key === b)));
  assert.equal(q[0].tone, "critical"); assert.ok(q.slice(0, 2).every((x) => x.tone === "critical"));
  assert.ok(!q.some((x) => x.key === "cam-2"), "a browser webcam nobody started is not an alarm");
  assert.ok(!q.some((x) => x.key === "alert-7"), "a reviewed alert is not open");
  assert.equal(q.at(-1)!.tone, "review");
  assert.equal(healthOverall({ queue: q, liveConnected: true }).level, "critical");
  assert.equal(healthOverall({ queue: q.filter((x) => x.tone !== "critical"), liveConnected: true }).level, "attention");
  assert.equal(healthOverall({ queue: [], liveConnected: false }).level, "attention", "no live updates is worth attention");
  assert.equal(healthOverall({ queue: [], liveConnected: true }).text, "Normal");
});

test("recognition rows list only registered people, never unknown faces or technical events", () => {
  const ev = (id: number, outcome: string, student: EventLite["student"]): EventLite => ({ id, ts: "2026-11-01T03:00:00Z", outcome, detail: "", input_source: "live", camera: { code: "CAM-01", name: "Gate" }, student });
  const rows = recognitionRows([ev(1, "unrecognized", null), ev(2, "normal", { full_name: "A B", student_code: "S1" }), ev(3, "technical", null), ev(4, "cross_branch", { full_name: "C D", student_code: "S2" })], 5);
  assert.deepEqual(rows.map((r) => r.id), [2, 4]);
  assert.equal(initials("Zara Mehta"), "ZM"); assert.equal(initials("  "), "?");
});

test("event lines are plain, neutral for unknown faces, and flag a technical failure", () => {
  const base = { id: 1, ts: "", input_source: "live", camera: { code: "C", name: "n" }, student: null };
  assert.deepEqual(eventLine({ ...base, outcome: "unrecognized", detail: "" }), { text: "Unidentified face (no identity claimed)", dot: "muted" });
  assert.equal(eventLine({ ...base, outcome: "technical", detail: "Camera disconnected or unreachable (x); no recognition performed." }).dot, "warn");
  assert.equal(eventLine({ ...base, outcome: "technical", detail: "Camera reconnected; recognition resumed." }).dot, "ok");
});

test("rates, sizes and the grid are formatted honestly", () => {
  assert.equal(rateText(null), "not measured");
  assert.equal(rateText(1_550_000), "12.4 Mbps");
  assert.equal(rateText(500), "4 kbps");
  assert.equal(bytesText(3 * 1024 ** 4), "3.0 TB"); assert.equal(bytesText(null), "?");
  const list = [{ source_type: "ip" }, { source_type: "webcam" }, { source_type: "none" }, { source_type: "video_file" }, { source_type: "ip" }];
  assert.equal(gridCameras(list, 9).length, 3, "no picture exists for a webcam or an unconfigured channel");
  assert.equal(gridCameras(list, 2).length, 2);
  assert.deepEqual([4, 9, 16].map(gridCols), [2, 3, 4]);
});

test("the Dashboard is wired to real endpoints, holds no sample data, and never labels a match as proof", () => {
  const d = src("pages/Dashboard.tsx");
  for (const p of ["/cameras", "/nvr/devices", "/nvr/storage-summary", "/alerts?status=pending", "/events?limit=40", "/system/resources"]) assert.ok(d.includes(`"${p}"`), p);
  assert.doesNotMatch(d, /Ahmed|Ayaan|ST-1023|192\.168\.|NVR-0[12]|CAM-0[1-9]|Student ID: ST/, "no invented operational data");
  assert.match(d, /Provisional match/); assert.doesNotMatch(d, />Matched</);
  assert.match(d, /<LiveImage cameraId=\{c\.id\}/, "actual Live View pictures");
  assert.match(d, /DashboardDetails/, "the previous tables and charts remain reachable");
});

test("the menu keeps every entry and its permission rule; the new look is scoped away from the Login page", () => {
  const app = src("App.tsx"), nav = src("components/SideNav.tsx") + src("navModel.ts"), css = src("styles.css");
  assert.match(app, /<SideNav items=\{NAV\.filter\(\(\[, , adminOnly\]\) => role === "admin" \|\| !adminOnly\)\}/);
  const keys = [...app.matchAll(/\["(\w+)", "[^"]+", (?:true|false), "\w+"\]/g)].map((m) => m[1]);
  const placed = new Set([...nav.matchAll(/"(\w+)"/g)].map((m) => m[1]));
  for (const k of keys) assert.ok(placed.has(k), `${k} is reachable from the menu`);
  assert.match(app, /className="app vms"/);
  const start = css.indexOf("Smart CCTV: approved Dashboard identity");
  assert.ok(start > 0);
  const added = css.slice(start);
  assert.doesNotMatch(added.replace(/^[^]*?\*\/\n/, ""), /(^|\n)\s*\.login/, "the Login rules are not touched");
  assert.match(added, /^[^]*\.app\.vms \{/);
  assert.match(app, /<form className="login panel"/, "the Login markup is unchanged");
});
