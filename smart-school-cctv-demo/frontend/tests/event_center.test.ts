import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ageText, dayLabel, rateCaption, ringDash, trendBars } from "../src/eventCenterView.ts";
import type { TrendDay } from "../src/eventCenterView.ts";

const day = (date: string, c = 0, r = 0, u = 0, g = 0): TrendDay => ({ date, cross_branch: c, rule_match: r, unrecognized: u, recognition: g });

test("the processing ring is empty (not 0% or 100%) when there were no alerts, and exact otherwise", () => {
  assert.equal(ringDash(null).label, "-");
  assert.match(ringDash(null).dash, /^0 /);
  assert.equal(ringDash(40).label, "40%");
  assert.equal(ringDash(33.3).label, "33.3%");
  const full = ringDash(100, 54).dash.split(" ");
  assert.equal(full[0], full[1], "a full ring covers the whole circle");
  assert.equal(ringDash(250).dash, ringDash(100).dash, "never more than a full ring");
});

test("trend bars are scaled to the busiest day and stacked by type", () => {
  const b = trendBars([day("2026-10-28", 2, 0, 2), day("2026-10-29"), day("2026-10-30", 1)]);
  assert.deepEqual(b.map((x) => x.total), [4, 0, 1]);
  assert.equal(b[0].frac, 1);
  assert.equal(b[2].frac, 0.25);
  assert.deepEqual(b[0].segments.map((s) => [s.kind, s.n]), [["cross_branch", 2], ["unrecognized", 2]]);
  assert.deepEqual(b[1].segments, [], "an empty day has no segments");
  assert.equal(trendBars([day("2026-10-30")])[0].frac, 0, "a week without alerts is flat, not full");
});

test("wording is honest about what the numbers are", () => {
  assert.equal(ageText(null), "none waiting");
  assert.equal(ageText(0.4), "under an hour");
  assert.equal(ageText(5), "5 hours");
  assert.equal(ageText(1), "1 hour");
  assert.equal(ageText(960), "40 days");
  assert.equal(dayLabel("2026-10-30"), "30 Oct");
  assert.equal(rateCaption({ window_total: 5, window_processed: 2, days: 7 }), "2 of 5 alerts of the last 7 days handled");
  assert.equal(rateCaption({ window_total: 0, window_processed: 0, days: 7 }), "No alerts in the last 7 days");
});

test("the Event Center is in the menu for everyone, reads the server's numbers, and acts only through the existing review route", () => {
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  assert.match(app, /\["events", "Event Center", false,/);
  assert.match(app, /page === "events" && <EventCenter/);
  const page = readFileSync(new URL("../src/pages/EventCenter.tsx", import.meta.url), "utf8");
  assert.match(page, /api<EventCenterData>\(`\/event-center\?days=\$\{days\}`\)/);
  assert.match(page, /`\/alerts\/\$\{cur\.id\}\/review`, \{ method: "POST", json: \{ action, notes: "" \} \}/);
  assert.match(page, /action: "acknowledge" \| "dismiss"/, "only the two actions the voice alerts use; consequential ones stay in Alerts");
  assert.match(page, /not proof of identity/);
  assert.doesNotMatch(page, /Math\.random|mock|fake/i, "no invented numbers");
});
