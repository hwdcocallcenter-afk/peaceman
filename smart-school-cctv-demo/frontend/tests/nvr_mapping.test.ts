import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { applyMappings, autoAssign, emptyRows, mappingProblems, mappingTargets, samePicture, stopAfter } from "../src/nvrMapping.ts";
import type { ChannelResult, MapCamera, MapRow } from "../src/nvrMapping.ts";

const cams: MapCamera[] = [
  { id: 1, code: "CAM-01", name: "Main Gate", source_type: "ip" }, { id: 2, code: "CAM-02", name: "East", source_type: "ip" },
  { id: 3, code: "CAM-03", name: "Library", source_type: "none" }, { id: 4, code: "CAM-04", name: "Sports", source_type: "none" },
  { id: 5, code: "CAM-05", name: "Local Webcam", source_type: "webcam" },
];
const ok = (channel: number, fingerprint = "f" + channel): ChannelResult => ({ channel, status: "available", ok: true, message: "", fingerprint });
const all = [1, 2, 3, 4, 5, 6, 7, 8].map((n) => ok(n));
const rows = (patch: Record<number, Partial<MapRow>>) => emptyRows().map((r) => ({ ...r, ...(patch[r.channel] ?? {}) }));

test("the browser webcam is never offered as a mapping target", () => {
  assert.deepEqual(mappingTargets(cams).map((c) => c.code), ["CAM-01", "CAM-02", "CAM-03", "CAM-04"]);
});

test("nothing is mapped until the administrator chooses", () => {
  assert.ok(emptyRows().every((r) => r.target === ""));
  assert.deepEqual(mappingProblems(emptyRows(), all, cams), ["Choose a camera for at least one channel."]);
});

test("the full mapping CAM-01..04 and new CAM-06..09 passes and is sent exactly", () => {
  const r = rows({ 1: { target: 1 }, 2: { target: 2 }, 3: { target: 3 }, 4: { target: 4 },
    ...Object.fromEntries([5, 6, 7, 8].map((n) => [n, { target: "new", code: `cam-0${n + 1}`, name: `Gate ${n}`, branchId: 10 + n }])) });
  assert.deepEqual(mappingProblems(r, all, cams), []);
  const body = applyMappings(r);
  assert.equal(body.length, 8);
  assert.deepEqual(body[0], { channel: 1, camera_id: 1 });
  assert.deepEqual(body[7], { channel: 8, new_camera: { code: "CAM-09", name: "Gate 8", branch_id: 18 } });
});

test("one camera on two channels, a repeated new ID and an existing ID are refused", () => {
  assert.match(mappingProblems(rows({ 1: { target: 1 }, 2: { target: 1 } }), all, cams).join(" "), /CAM-01 is chosen for channels 1 and 2/);
  const dupNew = rows({ 5: { target: "new", code: "CAM-06", name: "a", branchId: 1 }, 6: { target: "new", code: "CAM-06", name: "b", branchId: 1 } });
  assert.match(mappingProblems(dupNew, all, cams).join(" "), /CAM-06 is used for channels 5 and 6/);
  assert.match(mappingProblems(rows({ 5: { target: "new", code: "CAM-02", name: "a", branchId: 1 } }), all, cams).join(" "), /CAM-02 already exists/);
});

test("a new camera needs a site chosen by the administrator: none is guessed", () => {
  const p = mappingProblems(rows({ 5: { target: "new", code: "CAM-06", name: "Gate", branchId: null } }), all, cams);
  assert.deepEqual(p, ["Channel 5: choose the site of the new camera."]);
});

test("an unavailable channel cannot be mapped", () => {
  const res = all.map((r) => (r.channel === 7 ? { ...r, status: "no_stream" as const, ok: false } : r));
  assert.match(mappingProblems(rows({ 7: { target: 3 } }), res, cams).join(" "), /Channel 7 has no working picture/);
});

test("discovery stops after a refused login and flags channels that send the same picture", () => {
  assert.equal(stopAfter({ channel: 1, status: "login_refused", ok: false, message: "" }), true);
  assert.equal(stopAfter({ channel: 1, status: "not_tested", ok: false, message: "", blocked: true }), true);
  assert.equal(stopAfter({ channel: 1, status: "no_picture", ok: false, message: "" }), false, "one empty channel does not stop the others");
  assert.equal(stopAfter({ channel: 2, status: "no_answer", ok: false, message: "" }), false, "a channel the recorder did not answer does not stop the others");
  const twins = samePicture([ok(1, "x"), ok(2, "x"), ok(3, "y")]);
  assert.deepEqual([...twins.entries()], [[1, [2]], [2, [1]]]);
});

test("the dialog tests channels one after another and never shows a password", () => {
  const src = readFileSync(new URL("../src/components/NvrDiscovery.tsx", import.meta.url), "utf8");
  assert.match(src, /for \(const channel of list\) \{[^]*?await api<ChannelResult>\("\/nvr\/probe"/);
  assert.match(src, /api<DiscoverResult>\(`\/nvr\/devices\/\$\{device\.id\}\/discover`/, "a registered recorder is asked for its own channel list");
  assert.match(src, /if \(r\.stage === "auth" \|\| r\.stage === "network"\) \{ setChannels\(\[\]\)/, "a refused login or unreachable recorder tests no channel");
  assert.match(src, /if \(stopAfter\(r\)\)/);
  assert.match(src, /confirm: true/);
  assert.match(src, /window\.confirm\(`Apply this mapping/);
  assert.doesNotMatch(src, /has_password \?\? |value=\{.*password.*\}.*type="text"/);
});

test("Auto-assign fills channels 1-4 -> CAM-01..04 and 5-8 -> new CAM-06..09, skipping the webcam, without choosing a site", () => {
  const r = autoAssign(all, cams);
  assert.deepEqual(r.slice(0, 4).map((x) => x.target), [1, 2, 3, 4]);
  assert.deepEqual(r.slice(4).map((x) => [x.target, x.code, x.branchId]), [["new", "CAM-06", null], ["new", "CAM-07", null], ["new", "CAM-08", null], ["new", "CAM-09", null]]);
  assert.ok(r.every((x) => x.target !== 5), "CAM-05 (webcam) is never assigned");
  assert.deepEqual(mappingProblems(r, all, cams), [5, 6, 7, 8].map((n) => `Channel ${n}: choose the site of the new camera.`), "only the sites are left to choose");
  const done = r.map((x) => (x.target === "new" ? { ...x, branchId: 3 } : x));
  assert.deepEqual(mappingProblems(done, all, cams), []);
});

test("Auto-assign leaves channels without a picture unmapped and reuses cameras that already exist", () => {
  const res = all.map((x) => (x.channel === 3 || x.channel === 7 ? { ...x, status: "no_picture" as const, ok: false } : x));
  const withSix = [...cams, { id: 6, code: "CAM-06", name: "Old", source_type: "none" }, { id: 7, code: "CAM-07", name: "Demo", source_type: "simulated" }];
  const r = autoAssign(res, withSix);
  assert.equal(r[2].target, "", "channel 3 has no picture");
  assert.equal(r[6].target, "", "channel 7 has no picture");
  assert.equal(r[4].target, 6, "CAM-06 already exists: it is reused, not created again");
  assert.equal(r[5].target, "", "CAM-07 is a demo source and is left alone");
  assert.deepEqual(autoAssign([], cams).map((x) => x.target), Array(8).fill(""), "nothing is assigned before a test");
});

test("with a registered recorder, Auto-assign keeps every existing channel assignment and fills only the free channels", () => {
  // on site: CAM-01 shows channel 1, CAM-02 channel 3, CAM-03 channel 5, CAM-04 channel 4 (CAM-05 is the webcam)
  const site: MapCamera[] = [1, 2, 3, 4].map((id) => ({ id, code: `CAM-0${id}`, name: "x", source_type: "ip" })).concat([{ id: 5, code: "CAM-05", name: "Webcam", source_type: "webcam" }]);
  const r = autoAssign(all, site, [1, 2, 3, 4, 5, 6, 7, 8], { 1: 1, 3: 2, 5: 3, 4: 4 });
  assert.deepEqual(r.map((x) => (x.target === "new" ? x.code : x.target)), [1, "CAM-06", 2, 4, 3, "CAM-07", "CAM-08", "CAM-09"]);
  assert.ok(r.every((x) => x.target !== 5), "the webcam is never assigned");
});

test("Auto-assign for 16 channels uses unconnected cameras first, then the next free IDs, and leaves dead channels alone", () => {
  const ch = Array.from({ length: 16 }, (_, i) => i + 1);
  const res = ch.map((n) => (n === 2 ? { ...ok(n), status: "no_picture" as const, ok: false } : ok(n)));
  const r = autoAssign(res, cams, ch, { 1: 1 });
  assert.equal(r[0].target, 1);
  assert.equal(r[1].target, "", "channel 2 has no picture");
  assert.deepEqual([r[2].target, r[3].target], [3, 4], "CAM-03 and CAM-04 have no source yet, so they are used first");
  assert.equal(r[4].code, "CAM-06");
  assert.equal(r[15].code, "CAM-17");
  assert.equal(new Set(r.filter((x) => x.target === "new").map((x) => x.code)).size, 12, "no new ID is used twice");
});

test("channels the recorder reports as empty or offline are shown as such and not tested; others are tested", async () => {
  const { reportedResult } = await import("../src/nvrMapping.ts");
  assert.equal(reportedResult({ channel: 3, title: "", state: "empty" })?.status, "empty");
  assert.equal(reportedResult({ channel: 4, title: "", state: "offline" })?.status, "offline");
  assert.equal(reportedResult({ channel: 1, title: "", state: "online" }), null);
  assert.equal(reportedResult({ channel: 2, title: "", state: "unknown" }), null);
  assert.deepEqual(mappingProblems(rows({ 3: { target: 3 } }), [{ channel: 3, status: "empty", ok: false, message: "" }], cams), ["Channel 3 has no working picture, so it cannot be mapped."]);
});

test("the site of a new camera is pre-selected from the cameras already on the recorder, so Apply is not blocked; it can still be changed", async () => {
  const { defaultBranchId } = await import("../src/nvrMapping.ts");
  const cams = [{ id: 1, code: "CAM-01", name: "a", source_type: "ip", branch: { id: 7 } }, { id: 2, code: "CAM-02", name: "b", source_type: "ip", branch: { id: 7 } },
    { id: 3, code: "CAM-03", name: "c", source_type: "ip", branch: { id: 9 } }, { id: 5, code: "CAM-05", name: "w", source_type: "webcam", branch: { id: 9 } }];
  assert.equal(defaultBranchId(cams, { 1: 1, 2: 3 }), 7, "tie on the recorder's own cameras: the lower site id");
  assert.equal(defaultBranchId(cams, { 3: 3 }), 9, "the recorder's cameras decide first");
  assert.equal(defaultBranchId(cams), 7, "without a recorder: most network cameras");
  assert.equal(defaultBranchId([]), null, "no camera: nothing to pre-select, and the site must still be chosen");
  const all = Array.from({ length: 16 }, (_, i) => ({ channel: i + 1, status: "available" as const, ok: true, message: "" }));
  const rows = autoAssign(all, cams, all.map((r) => r.channel), { 1: 1, 3: 2, 5: 3 }, 7);
  const fresh = rows.filter((r) => r.target === "new");
  assert.ok(fresh.length >= 10 && fresh.every((r) => r.branchId === 7), "every new camera starts on the default site");
  assert.deepEqual(mappingProblems(rows, all, cams), [], "nothing blocks Apply");
  assert.deepEqual(applyMappings(rows).filter((m) => "new_camera" in m).every((m) => (m as { new_camera: { branch_id: number } }).new_camera.branch_id === 7), true);
});

test("after Apply the workspace is filled with the recorders' cameras", async () => {
  const { readFileSync } = await import("node:fs");
  const page = readFileSync(new URL("../src/pages/LiveView.tsx", import.meta.url), "utf8");
  assert.match(page, /const fillWorkspace = \(\) => \{[^]*?openAll\(s, defaultOrder\(d, c as unknown as TreeCam\[\]\)\)/);
  assert.match(page, /<NvrDiscovery [^]*?onChange=\{fillWorkspace\}/);
});
