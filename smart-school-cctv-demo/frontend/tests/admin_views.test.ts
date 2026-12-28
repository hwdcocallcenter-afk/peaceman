import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { configRows, dayTotals, durationText, incidentKinds, incidentTone, kindRows, reportCsv, roleAccess, siteRollup, toCsv } from "../src/adminViews.ts";

const src = (f: string) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");

test("durations read at a glance and unknown values are not invented", () => {
  assert.equal(durationText(40), "40 s");
  assert.equal(durationText(720), "12 min");
  assert.equal(durationText(3 * 3600 + 5 * 60), "3 h 05 min");
  assert.equal(durationText(3 * 86400 + 2 * 3600), "3 d 2 h");
  assert.equal(durationText(null), "-");
  assert.equal(durationText(-5), "-");
});

test("incident tone always comes with its word", () => {
  assert.deepEqual(incidentTone({ closed_at: null, recovered_at: null, state: "down" }), { tone: "bad", word: "Open" });
  assert.deepEqual(incidentTone({ closed_at: null, recovered_at: "t", state: "recovering" }), { tone: "warn", word: "Recovering" });
  assert.deepEqual(incidentTone({ closed_at: "t", recovered_at: "t", state: "closed" }), { tone: "ok", word: "Closed" });
});

test("incident type filter lists each server kind once, with the server's label", () => {
  const rows = [{ kind: "camera_down", kind_label: "Camera offline" }, { kind: "nvr_down", kind_label: "Recorder offline" }, { kind: "camera_down", kind_label: "Camera offline" }] as never;
  assert.deepEqual(incidentKinds(rows), [{ kind: "camera_down", label: "Camera offline" }, { kind: "nvr_down", label: "Recorder offline" }]);
});

test("site rollup counts real health states per site and never guesses", () => {
  const sites = [{ id: 1, name: "Main", city: "M", active: true }, { id: 2, name: "North", city: "", active: true }, { id: 3, name: "Empty", city: "", active: false }];
  const h = [
    { id: 1, code: "C1", name: "a", branch: "Main", health_state: "healthy" }, { id: 2, code: "C2", name: "b", branch: "Main", health_state: "offline" },
    { id: 3, code: "C3", name: "c", branch: "Main", health_state: "healthy" }, { id: 4, code: "C4", name: "d", branch: "North", health_state: "reconnecting" },
    { id: 5, code: "C5", name: "e", branch: "North", health_state: "demo" }, { id: 6, code: "C6", name: "f", branch: "North", health_state: "unconfigured" },
  ];
  const [main, north, empty] = siteRollup(sites, h);
  assert.deepEqual([main.cameras, main.healthy, main.problems, main.level], [3, 2, 1, "warn"]);
  assert.deepEqual([north.cameras, north.healthy, north.problems, north.demo, north.notMonitored, north.level], [3, 0, 1, 1, 1, "bad"]);
  assert.deepEqual([empty.cameras, empty.level], [0, "none"]);
});

test("settings rows are read-only translations of the server answer; missing values show '-'", () => {
  const rows = Object.fromEntries(configRows({ display_language: "so", retention_days: 30, liveness_detection: false, face_engine_available: true }));
  assert.equal(rows["Display language"], "Somali");
  assert.equal(rows["Event retention"], "30 days");
  assert.equal(rows["Liveness (anti-spoofing) detection"], "No");
  assert.equal(rows["Time zone"], "-");
  assert.equal(rows["SMS configured"], "-");
  assert.ok(!configRows({}).some(([k]) => /threshold|similarity|margin/i.test(k)), "recognition thresholds are never shown");
});

const ec = {
  days: 7, timezone: "Africa/Mogadishu", window_total: 5, window_processed: 3, processing_rate: 60, pending_total: 2, pending_by_kind: {}, oldest_pending_at: null, oldest_pending_hours: null,
  by_kind: { cross_branch: { total: 3, processed: 2, pending: 1 }, unrecognized: { total: 2, processed: 1, pending: 1 } },
  trend: [{ date: "2026-11-04", cross_branch: 1, rule_match: 0, unrecognized: 2, recognition: 0 }, { date: "2026-11-05", cross_branch: 2, rule_match: 0, unrecognized: 0, recognition: 0 }],
  top_cameras: [{ code: "CAM-05", name: "Lobby, east", pending: 2 }],
};

test("report rows and day totals come straight from the event-center answer", () => {
  assert.deepEqual(kindRows(ec as never).map((r) => [r.label, r.total]), [["Cross-site warning", 3], ["Unidentified face", 2]]);
  assert.deepEqual(dayTotals(ec as never), [{ date: "2026-11-04", total: 3 }, { date: "2026-11-05", total: 2 }]);
});

test("CSV export quotes commas and neutralises spreadsheet formulas", () => {
  assert.equal(toCsv([["a,b", 'say "hi"', "=1+1", null, 3]]), '"a,b","say ""hi""",\'=1+1,,3\r\n');
  const csv = reportCsv(ec as never);
  assert.match(csv, /^Section,Item,Total,Processed,Pending\r\n/);
  assert.match(csv, /Cameras with pending alerts,"CAM-05 Lobby, east",,,2/);
});

test("the role table mirrors the menu's administrator-only flags", () => {
  const a = roleAccess([["alerts", "Alerts", false, "alert"], ["users", "Users & Roles", true, "users"]]);
  assert.deepEqual(a.map((x) => [x.page, x.admin, x.reviewer]), [["alerts", true, true], ["users", true, false]]);
});

test("new pages use only existing server routes and do not pretend to edit what the server cannot", () => {
  assert.match(src("pages/Incidents.tsx"), /\/health-incidents\?state=/);
  assert.match(src("pages/Sites.tsx"), /api<SiteLite\[\]>\("\/branches"\)/);
  assert.match(src("pages/Users.tsx"), /"\/officers\/users"/);
  assert.match(src("pages/Account.tsx"), /\/auth\/mfa\/setup[^]*\/auth\/mfa\/enable[^]*\/auth\/mfa\/disable[^]*\/auth\/logout-all/);
  for (const f of ["pages/Sites.tsx", "pages/Users.tsx", "pages/Settings.tsx"]) {
    assert.doesNotMatch(src(f), /method: "(POST|PUT|DELETE)"/, `${f} is read-only`);
  }
  assert.match(src("App.tsx"), /\["users", "Users & Roles", true, "users"\], \["settings", "Settings", true, "settings"\]/, "users and settings stay administrator-only");
});
