import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fmtDate, setDisplayTimezone } from "../src/timefmt.ts";
import { webcamHelp } from "../src/cameraState.ts";

test("registration date rolls to the next calendar day in Mogadishu", () => {
  setDisplayTimezone("Africa/Mogadishu");
  assert.match(fmtDate("2026-03-01T21:30:00Z"), /^02 Mar 2026$/);
  assert.match(fmtDate("2026-03-01T20:59:00Z"), /^01 Mar 2026$/);
});

test("Registry form has no manual authorisation date inputs and shows one registration date", () => {
  const src = readFileSync(new URL("../src/pages/Students.tsx", import.meta.url), "utf8");
  assert.ok(!src.includes("Authorised from"));
  assert.ok(!src.includes("Authorisation expires"));
  assert.ok(!/type="date"[^\n]*valid_from/.test(src));
  assert.ok(src.includes("Taariikhda Diiwaangelinta"));
});

test("webcam off explains how to start it and never says live", () => {
  const h = webcamHelp({ active: false, scanning: false, error: "", serverState: "DISCONNECTED" });
  assert.match(h.steps.join(" "), /Start webcam/);
  assert.ok(!/live/i.test(h.title));
  const lost = webcamHelp({ active: false, scanning: false, error: "Permission denied", serverState: "DISCONNECTED" });
  assert.match(lost.steps.join(" "), /Reconnect webcam/);
});

test("webcam preview without frames at the server is flagged", () => {
  const h = webcamHelp({ active: true, scanning: true, error: "", serverState: "DISCONNECTED" });
  assert.match(h.title, /no frames/);
  assert.equal(webcamHelp({ active: true, scanning: true, error: "", serverState: "LIVE" }).steps.length, 0);
});
