import test from "node:test";
import assert from "node:assert/strict";
import { connectLabel, emptyForm, formProblem, placeholder, sourceBody, testTone } from "../src/cameraSetup.ts";

const ok = () => ({ ...emptyForm(1, "Main Gate", "CAM-01"), host: "192.168.1.50" });

test("the form explains what is missing or wrong before anything is sent", () => {
  assert.equal(formProblem(ok()), null);
  assert.match(formProblem({ ...ok(), name: " " })!, /name/);
  assert.match(formProblem({ ...ok(), code: "x" })!, /camera ID/);
  assert.match(formProblem({ ...ok(), host: "" })!, /address/);
  assert.match(formProblem({ ...ok(), host: "rtsp://10.0.0.1" })!, /letters, digits/);
  assert.match(formProblem({ ...ok(), host: "a b" })!, /letters, digits/);
  assert.match(formProblem({ ...ok(), port: "70000" })!, /port/);
  assert.match(formProblem({ ...ok(), path: "/a b" })!, /spaces/);
  assert.match(formProblem({ ...ok(), kind: "nvr", vendor: "custom" })!, /stream path/);
  assert.equal(formProblem({ ...ok(), kind: "nvr", vendor: "hikvision" }), null);
  assert.match(formProblem({ ...ok(), kind: "nvr", channel: 0 })!, /channel/);
  assert.match(formProblem({ ...ok(), kind: "local_device" })!, /USB camera/);
  assert.equal(formProblem({ ...ok(), kind: "local_device", deviceIndex: 0 }), null);
  assert.match(formProblem({ ...ok(), advancedUrl: "ftp://x" })!, /rtsp:\/\//);
  assert.equal(formProblem({ ...ok(), host: "", advancedUrl: "rtsp://u:p@10.0.0.1/s" }), null);
});

test("the request carries the password only when one was typed, so a blank keeps the saved one", () => {
  const body = sourceBody({ ...ok(), port: "554", username: "admin", path: "/s" });
  assert.deepEqual(body, { kind: "ip", protocol: "rtsp", host: "192.168.1.50", port: 554, username: "admin", path: "/s" });
  assert.equal("password" in body, false);
  assert.equal(sourceBody({ ...ok(), password: "pw" }).password, "pw");
  assert.deepEqual(sourceBody({ ...ok(), kind: "nvr", vendor: "dahua", channel: 2, stream: "sub" }),
    { kind: "nvr", protocol: "rtsp", host: "192.168.1.50", vendor: "dahua", channel: 2, stream: "sub" });
  assert.deepEqual(sourceBody({ ...ok(), kind: "local_device", deviceIndex: 1 }), { kind: "local_device", device_index: 1 });
  assert.deepEqual(sourceBody({ ...ok(), advancedUrl: " rtsp://h/s " }), { kind: "ip", url: "rtsp://h/s" });
});

test("a channel without a picture shows a clear placeholder instead of footage", () => {
  assert.deepEqual(placeholder({ source_type: "none", source_state: "UNCONFIGURED" }), { title: "Camera Not Connected", text: "Ready to connect a camera", action: "connect" });
  const d = placeholder({ source_type: "ip", source_state: "DISCONNECTED", source_message: "Not reachable.", last_error: "refused" })!;
  assert.equal(d.title, "Camera Disconnected");
  assert.match(d.text, /refused/);
  assert.equal(d.action, "edit");
  assert.equal(placeholder({ source_type: "ip", source_state: "LIVE" }), null);
  assert.equal(placeholder({ source_type: "simulated", source_state: "VIDEO DEMO" }), null);
  assert.equal(placeholder({ source_type: "webcam", source_state: "DISCONNECTED" }), null);
  assert.equal(connectLabel({ source_type: "none" }), "Connect Camera");
  assert.equal(connectLabel({ source_type: "ip" }), "Edit connection");
});

test("a connection test result is shown as passed, failed or only a note", () => {
  assert.equal(testTone(null), "idle");
  assert.equal(testTone({ ok: true, stage: "frame", message: "", checked: true }), "ok");
  assert.equal(testTone({ ok: true, stage: "none", message: "", checked: false }), "note");
  assert.equal(testTone({ ok: false, stage: "network", message: "" }), "fail");
});
test("a new recorder connection defaults to the lighter sub stream (saved connections are not changed)", () => {
  assert.equal(emptyForm(1).stream, "sub");
});
