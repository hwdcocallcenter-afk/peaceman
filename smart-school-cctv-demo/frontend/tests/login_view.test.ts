import test from "node:test";
import assert from "node:assert/strict";
import { LOGIN_TEXT, cleanCode, loginErrorKey, markSessionEnded, takeSessionEnded } from "../src/loginView.ts";

test("a failed sign-in never says whether the username exists", () => {
  assert.equal(loginErrorKey(401, "password"), "failed");
  assert.equal(loginErrorKey(400, "password"), "failed");
  assert.match(LOGIN_TEXT.en.failed, /username and password/);
});

test("the message depends on the step and on what the server answered", () => {
  assert.equal(loginErrorKey(401, "mfa"), "wrongCode");
  assert.equal(loginErrorKey(429, "password"), "throttled");
  assert.equal(loginErrorKey(429, "mfa"), "throttled");
  assert.equal(loginErrorKey(0, "password"), "unreachable");
  assert.equal(loginErrorKey(500, "password"), "server");
});

test("English and Somali define exactly the same texts", () => {
  assert.deepEqual(Object.keys(LOGIN_TEXT.en).sort(), Object.keys(LOGIN_TEXT.so).sort());
  for (const k of Object.keys(LOGIN_TEXT.en) as (keyof typeof LOGIN_TEXT.en)[]) {
    if (k === "forgotMessage") continue;
    assert.ok(String(LOGIN_TEXT.so[k]).length > 0, k);
  }
});

test("the reset request message carries only the username, never a password", () => {
  assert.match(LOGIN_TEXT.en.forgotMessage("amina"), /"amina"/);
  assert.doesNotMatch(LOGIN_TEXT.en.forgotMessage(""), /"/);
});

test("the session-ended notice is shown once and then forgotten", () => {
  assert.equal(takeSessionEnded(), false);
  markSessionEnded();
  assert.equal(takeSessionEnded(), true);
  assert.equal(takeSessionEnded(), false);
});

test("the authenticator code accepts digits only, at most six", () => {
  assert.equal(cleanCode("12a3 456789"), "123456");
  assert.equal(cleanCode(""), "");
});
