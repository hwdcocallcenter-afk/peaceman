import test from "node:test";
import assert from "node:assert/strict";
import { KIND, ROLE, STATUS, isWaiting, modeNote, statusLabel, summary, switchLabel } from "../src/outboxView.ts";
import type { OutboxRow, OutboxStatus } from "../src/outboxView.ts";
import { roleLabels } from "../src/groupsView.ts";

const st = (o: Partial<OutboxStatus> = {}): OutboxStatus => ({ mode: "dry_run", enabled: true, provider: "dry_run", sends_real_messages: false, by_status: {}, total: 0, last_hour: 0, last_day: 0,
  limits: { per_recipient_hour: 6, per_hour: 30, per_day: 100 }, rules: { hold_max_s: 150, escalate_after_s: 900, max_attempts: 4 }, ...o });

test("the panel always says plainly what is in effect and whether anything can leave", () => {
  assert.match(modeNote(st()), /NOTHING is sent/);
  assert.match(modeNote(st({ enabled: false, mode: "off" })), /off/);
  assert.equal(modeNote(null), "");
  // a live mode that is requested but not in effect says so, with the reasons, and that nothing is sent
  const fail = modeNote(st({ requested_mode: "live_test", mode: "dry_run", problems: ["INCIDENT_SMS_PROVIDER is not set"] }));
  assert.match(fail, /live_test was requested but is NOT in effect/);
  assert.match(fail, /INCIDENT_SMS_PROVIDER is not set/);
  assert.match(fail, /NOTHING is sent/);
  const paused = modeNote(st({ mode: "live_test", requested_mode: "live_test", test_number: "+25*******004", paused: true }));
  assert.match(paused, /only to the one approved number \+25\*+004/);
  assert.match(paused, /PAUSED/);
  assert.match(modeNote(st({ mode: "live", requested_mode: "live", paused: false })), /ACTIVE/);
  assert.match(modeNote(st({ mode: "live", requested_mode: "live", paused: true, breaker_open: true })), /paused automatically/);
  assert.match(modeNote(st({ enabled: false, mode: "off", requested_mode: "banana" })), /not a valid mode/);
});

test("the switch is described as paused unless it is explicitly active", () => {
  assert.equal(switchLabel(undefined), "Sending is paused");
  assert.equal(switchLabel(true), "Sending is paused");
  assert.equal(switchLabel(false), "Sending is active");
});

test("every status the server can produce has wording and a badge", () => {
  for (const s of ["queued", "held", "suppressed", "sending", "dry_run", "sent", "delivered", "undelivered", "no_receipt", "failed", "cancelled", "rate_limited", "unconfirmed"]) assert.ok(STATUS[s], s);
  assert.equal(statusLabel("dry_run"), "Dry run");
  assert.equal(statusLabel("something_new"), "something_new");
  for (const k of ["down", "recovery", "escalation"]) assert.ok(KIND[k]);
  for (const r of ["group", "it", "senior"]) assert.ok(ROLE[r]);
});

test("the summary lists only the statuses that have messages, in a fixed order", () => {
  assert.equal(summary({ dry_run: 2, held: 3, failed: 0 }), "3 held, 2 dry run");
  assert.equal(summary({}), "");
});

test("only queued and held messages are waiting", () => {
  const row = (status: string) => ({ status }) as OutboxRow;
  assert.ok(isWaiting(row("held")) && isWaiting(row("queued")));
  assert.ok(!isWaiting(row("dry_run")) && !isWaiting(row("suppressed")));
});

test("officer roles read as words", () => {
  assert.deepEqual(roleLabels({ is_senior: true, is_it_team: true }), ["Senior Officer", "IT Team"]);
  assert.deepEqual(roleLabels({}), []);
});
