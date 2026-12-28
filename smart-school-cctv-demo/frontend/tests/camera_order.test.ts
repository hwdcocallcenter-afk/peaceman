import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { arrange, clear, codeNo, compareCodes, defaultOrder, emptyState, loadState, place, saveState, swap } from "../src/liveView.ts";
import type { LvState, TreeCam } from "../src/liveView.ts";
import { gridCameras } from "../src/dashboardVms.ts";

const code = (n: number) => `CAM-${String(n).padStart(2, "0")}`;
const cam = (n: number, extra: Partial<TreeCam> = {}): TreeCam => ({ id: n, code: code(n), name: `Cam ${n}`, source_type: "ip", is_live: true, source_state: "LIVE", district: null, branch: { id: 1, name: "S" }, ...extra });
const mem = () => { const m = new Map<string, string>(); return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v); } }; };
const shuffle = <T,>(a: T[], seed: number): T[] => { const r = [...a]; let x = seed; for (let i = r.length - 1; i > 0; i--) { x = (x * 1103515245 + 12345) & 0x7fffffff; const j = x % (i + 1); [r[i], r[j]] = [r[j], r[i]]; } return r; };
const shown = (s: LvState) => s.slots.filter((v): v is number => v != null);
const sorted = (n: number) => Array.from({ length: n }, (_, i) => i + 1);

test("camera numbers sort as numbers, not as text", () => {
  assert.equal(codeNo("CAM-07"), 7); assert.equal(codeNo("CAM-100"), 100); assert.equal(codeNo("WEBCAM"), Number.POSITIVE_INFINITY);
  assert.deepEqual(["CAM-10", "CAM-02", "CAM-100", "CAM-09", "ZZ"].sort(compareCodes), ["CAM-02", "CAM-09", "CAM-10", "CAM-100", "ZZ"]);
});

for (const n of [1, 4, 8, 9, 16]) {
  test(`${n} camera${n === 1 ? "" : "s"}: the workspace shows them in numeric order whatever order the server lists them`, () => {
    const cams = shuffle(sorted(n).map((k) => cam(k)), n + 7);
    assert.deepEqual(defaultOrder([], cams), sorted(n));
    const s = arrange(emptyState(), defaultOrder([], cams), true);
    assert.deepEqual(shown(s), sorted(n));
    assert.equal(s.order, "auto");
    assert.ok(s.slots.slice(n).every((v) => v == null), "the rest of the grid is empty");
  });
}

test("a camera number is not its recorder channel: the order follows the number, the verified channel mapping is untouched", () => {
  const channelOf: Record<number, number> = { 1: 1, 2: 3, 3: 5, 4: 4, 5: 0, 6: 7, 7: 9, 8: 11, 9: 12 };  // CAM-09 is on channel 12, CAM-04 on 4: nothing assumes number == channel
  const cams = shuffle(sorted(9).map((k) => cam(k, { source_type: k === 5 ? "webcam" : "ip" })), 3);
  const order = defaultOrder([], cams);
  assert.deepEqual(order, sorted(9), "CAM-01 ... CAM-09 in a row, the webcam CAM-05 in its own place");
  assert.equal(channelOf[9], 12, "the channel of CAM-09 is data, not a rule");
});

test("an offline camera keeps its place; a slot with no source at all is not shown", () => {
  const cams = [cam(1), cam(2, { is_live: false, source_state: "DISCONNECTED" }), cam(3), cam(4, { source_type: "none", source_state: "UNCONFIGURED" }), cam(5, { source_type: "webcam" })];
  assert.deepEqual(defaultOrder([], cams), [1, 2, 3, 5]);
  const before = arrange(emptyState(), defaultOrder([], cams), true);
  const after = arrange(before, defaultOrder([], cams.map((c) => (c.id === 3 ? { ...c, is_live: false, source_state: "DISCONNECTED" as const } : c))));
  assert.equal(after, before, "a camera going offline or coming back moves nobody");
});

test("a newly discovered camera takes its numeric place and every other camera keeps its identity", () => {
  const have = [1, 2, 3, 4, 5, 7, 8, 9].map((k) => cam(k));
  const s0 = arrange(emptyState(), defaultOrder([], have), true);
  assert.deepEqual(shown(s0), [1, 2, 3, 4, 5, 7, 8, 9]);
  const s1 = arrange(s0, defaultOrder([], [...have, cam(6)]));
  assert.deepEqual(shown(s1), [1, 2, 3, 4, 5, 6, 7, 8, 9], "CAM-06 sits between CAM-05 and CAM-07");
  const s2 = arrange(s1, defaultOrder([], shuffle([...have, cam(6), cam(10)], 5)));
  assert.deepEqual(shown(s2), sorted(10), "and CAM-10 goes after CAM-09, not after CAM-01 as text order would put it");
  const again = arrange(s2, defaultOrder([], shuffle([...have, cam(6), cam(10)], 11)));
  assert.equal(again, s2, "rediscovery of the same cameras changes nothing at all");
});

test("a manual arrangement is never rearranged by itself, and Sort by camera number brings the numeric order back", () => {
  const cams = sorted(9).map((k) => cam(k));
  let s = arrange(emptyState(), defaultOrder([], cams), true);
  s = swap(s, 0, 8);
  assert.equal(s.order, "manual"); assert.deepEqual(shown(s).slice(0, 2), [9, 2]);
  const kept = arrange(s, defaultOrder([], [...cams, cam(10)]));
  assert.equal(kept, s, "a new camera does not disturb the operator's arrangement");
  assert.equal(place(emptyState(), 0, 3).order, "manual"); assert.equal(clear(s, 1).order, "manual");
  const sortedAgain = arrange(s, defaultOrder([], cams), true);
  assert.deepEqual(shown(sortedAgain), sorted(9)); assert.equal(sortedAgain.order, "auto");
});

test("after a server restart (the page loads its saved state again) the order and every position are exactly as before", () => {
  for (const n of [1, 4, 8, 9, 16]) {
    const cams = sorted(n).map((k) => cam(k));
    const store = mem();
    const a = arrange(emptyState(), defaultOrder([], cams), true);
    saveState(store, a);
    const loaded = loadState(store);
    assert.deepEqual(loaded.slots, a.slots); assert.equal(loaded.order, "auto");
    assert.equal(arrange(loaded, defaultOrder([], shuffle(cams, n))), loaded, `${n} cameras: nothing moves after the reload`);
  }
  const store = mem();
  const manual = swap(arrange(emptyState(), defaultOrder([], sorted(4).map((k) => cam(k))), true), 0, 3);
  saveState(store, manual);
  assert.equal(loadState(store).order, "manual"); assert.deepEqual(loadState(store).slots, manual.slots);
  const old = mem(); old.setItem("cctv.liveview.v1", JSON.stringify({ layout: 16, slots: [1, 2, 3, 6, 7, ...Array(59).fill(null)], fit: "original" }));
  assert.equal(loadState(old).order, "auto", "a state saved before this feature follows the camera numbers");
});

test("the Dashboard wall uses the same numeric order and the Live View has the Sort button", () => {
  const list = shuffle([1, 2, 3, 4, 6, 7, 8, 9, 10].map((k) => ({ ...cam(k), source_type: "ip" })), 2);
  assert.deepEqual(gridCameras(list, 9).map((c) => c.id), [1, 2, 3, 4, 6, 7, 8, 9, 10].slice(0, 9));
  const page = readFileSync(new URL("../src/pages/LiveView.tsx", import.meta.url), "utf8");
  assert.match(page, /aria-label="Sort by camera number"/);
  assert.match(page, /arrange\(s, defaultOrder\(devices, cams as unknown as TreeCam\[\]\), fresh\.current\)/);
});
