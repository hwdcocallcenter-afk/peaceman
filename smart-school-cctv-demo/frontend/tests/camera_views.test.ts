import test from "node:test";
import assert from "node:assert/strict";
import { MAX_NAME, MAX_VIEWS, STORAGE_KEY, addView, arrange, columnsFor, deleteView, emptyState, loadState, parseStored, renameView, saveState, selectView, serialize, setLayout, updateView } from "../src/cameraViews.ts";

const cams = [1, 2, 3, 4, 5].map((id) => ({ id, source_type: id === 5 ? "webcam" : id === 1 ? "ip" : "none" }));
const mem = () => { const m = new Map<string, string>(); return { m, getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) }; };
const ok = <T extends { ok: boolean }>(r: T) => { assert.equal(r.ok, true, JSON.stringify(r)); return r as Extract<T, { ok: true }>; };

test("the default wall is unchanged: every camera, automatic columns", () => {
  const a = arrange(cams, emptyState());
  assert.deepEqual(a.shown.map((c) => c.id), [1, 2, 3, 4, 5]);
  assert.equal(a.parked.length, 0);
  assert.equal(columnsFor(0), 0);
});

test("layouts 1, 4, 9 and 16 cap the tiles and set 1, 2, 3 and 4 columns", () => {
  for (const [l, n, cols] of [[1, 1, 1], [4, 4, 2], [9, 5, 3], [16, 5, 4]] as const) {
    const a = arrange(cams, setLayout(emptyState(), l));
    assert.equal(a.shown.length, n, `layout ${l}`);
    assert.equal(columnsFor(l), cols);
  }
});

test("a hidden browser webcam stays parked (kept mounted) so capture continues; other hidden cameras are not rendered", () => {
  const a = arrange(cams, setLayout(emptyState(), 1));
  assert.deepEqual(a.shown.map((c) => c.id), [1]);
  assert.deepEqual(a.parked.map((c) => c.id), [5]);
  const view = ok(addView(emptyState(), "Gate", 1, [2]));
  const b = arrange(cams, view.state);
  assert.deepEqual(b.shown.map((c) => c.id), [2]);
  assert.deepEqual(b.parked.map((c) => c.id), [5]);
  const c = arrange(cams, ok(addView(emptyState(), "With webcam", 4, [5, 2])).state);
  assert.deepEqual(c.shown.map((x) => x.id), [5, 2]);  // the view's own order
  assert.equal(c.parked.length, 0);
});

test("save, load, rename and delete a named view", () => {
  let s = ok(addView(emptyState(), "  Front   gate ", 4, [1, 2, 3])).state;
  assert.equal(s.views[0].name, "Front gate");
  assert.equal(s.activeId, s.views[0].id);
  const id = s.views[0].id;
  s = ok(addView(s, "Sports", 9, [4])).state;
  assert.equal(selectView(s, id).layout, 4);
  assert.equal(selectView(s, null).activeId, null);
  s = ok(renameView(s, id, "Main gate")).state;
  assert.equal(s.views.find((v) => v.id === id)!.name, "Main gate");
  s = ok(updateView(s, id, 9, [1, 2])).state;
  assert.deepEqual(s.views.find((v) => v.id === id)!.cameraIds, [1, 2]);
  s = deleteView(s, id);
  assert.equal(s.views.length, 1);
  assert.notEqual(s.activeId, id);
});

test("names must be present, short and unique; the number of views is limited; a view needs a camera", () => {
  let s = ok(addView(emptyState(), "A", 1, [1])).state;
  assert.equal(addView(s, "a", 1, [1]).ok, false);          // same name, any case
  assert.equal(addView(s, "   ", 1, [1]).ok, false);
  assert.equal(addView(s, "x".repeat(MAX_NAME + 1), 1, [1]).ok, false);
  assert.equal(addView(s, "B", 1, []).ok, false);
  const other = ok(addView(s, "B", 1, [2])).state;
  assert.equal(renameView(other, other.views[1].id, "A").ok, false);
  assert.equal(renameView(other, other.views[1].id, "B").ok, true); // keeping its own name is fine
  for (let i = 0; i < MAX_VIEWS + 3; i++) { const r = addView(s, `V${i}`, 1, [1], () => 0.1 + i / 100); if (r.ok) s = r.state; }
  assert.equal(s.views.length, MAX_VIEWS);
});

test("views persist across a reload and hold only camera ids and a layout", () => {
  const store = mem();
  const s = ok(addView(emptyState(), "Gate", 4, [1, 2])).state;
  assert.equal(saveState(store, s), true);
  const back = loadState(store);
  assert.deepEqual(back, s);
  const raw = store.m.get(STORAGE_KEY)!;
  assert.doesNotMatch(raw, /rtsp|http|password|@|source_url/i);
  assert.deepEqual(Object.keys(JSON.parse(raw).views[0]).sort(), ["cameraIds", "id", "layout", "name"]);
});

test("invalid saved data never breaks the wall", () => {
  for (const raw of [null, "", "not json", "[]", "null", '{"version":2}', '{"version":1,"views":"x"}', '{"version":1,"views":[1,null,{"id":5}]}']) {
    assert.deepEqual(parseStored(raw), emptyState(), String(raw));
  }
  const messy = parseStored(JSON.stringify({ version: 1, layout: 7, activeId: "zzz", views: [
    { id: "a", name: "Ok", layout: 4, cameraIds: [1, 1, -2, "x", 2.5, 3] },
    { id: "a", name: "Duplicate id", layout: 4, cameraIds: [1] },
    { id: "b", name: "Bad layout", layout: 5, cameraIds: [1] },
    { id: "c", name: "   ", layout: 4, cameraIds: [1] },
  ] }));
  assert.equal(messy.layout, 0);
  assert.equal(messy.activeId, null);
  assert.deepEqual(messy.views, [{ id: "a", name: "Ok", layout: 4, cameraIds: [1, 3] }]);
  assert.equal(parseStored(serialize({ views: [], activeId: "gone", layout: 9 })).activeId, null);
});

test("blocked or failing browser storage falls back safely", () => {
  const bad = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
  assert.deepEqual(loadState(bad), emptyState());
  assert.equal(saveState(bad, emptyState()), false);
  assert.deepEqual(loadState(null), emptyState());
  assert.equal(saveState(null, emptyState()), false);
});

test("deleted or unconfigured cameras are skipped and counted, never crash the view", () => {
  const view = ok(addView(emptyState(), "Old", 4, [2, 99, 3])).state;
  const a = arrange(cams, view);
  assert.deepEqual(a.shown.map((c) => c.id), [2, 3]);
  assert.equal(a.missing, 1);
  const none = arrange([], view);
  assert.deepEqual([none.shown.length, none.parked.length, none.missing], [0, 0, 3]);
});

// Regression: layouts 1 and 4 hid the CAM-05 tile by moving it into a SECOND list. React unmounts a component that moves between lists, and
// unmounting the tile stops the webcam and tells the server it is offline (the card went DISCONNECTED). The tile must stay in one keyed list.
import { readFileSync } from "node:fs";
import { tileList } from "../src/cameraViews.ts";

test("switching Auto -> 1 -> 4 -> Auto keeps the webcam tile in the one list, only its hidden flag changes", () => {
  let s = emptyState();
  const seen: boolean[] = [];
  for (const l of [0, 1, 4, 0, 9, 1, 0] as const) {
    s = setLayout(s, l);
    const list = tileList(cams, s);
    assert.deepEqual(list.filter((t) => !t.parked).map((t) => t.cam.id), cams.slice(0, l || 5).map((c) => c.id), `shown tiles in layout ${l}`);
    const web = list.find((t) => t.cam.id === 5);
    assert.ok(web, `the webcam tile exists in layout ${l}`);
    assert.equal(new Set(list.map((t) => t.cam.id)).size, list.length, "no camera twice");
    assert.equal(list.filter((t) => !t.parked).length, l === 0 ? 5 : Math.min(l, 5));
    seen.push(!!web.parked);
  }
  assert.deepEqual(seen, [false, true, true, false, false, true, false]);  // hidden at 1 and 4 (it is the 5th camera); shown for Auto and 9
});

test("a saved view that leaves the webcam out also keeps it mounted (parked)", () => {
  const v = ok(addView(emptyState(), "No webcam", 4, [1, 2])).state;
  const list = tileList(cams, v);
  assert.deepEqual(list.map((t) => [t.cam.id, t.parked]), [[1, false], [2, false], [5, true]]);
  const back = tileList(cams, setLayout(selectView(v, null), 0));
  assert.ok(back.every((t) => !t.parked));
});

test("the camera wall renders its tiles from that single list (the exact cause of the webcam stopping)", () => {
  const src = readFileSync(new URL("../src/pages/Cameras.tsx", import.meta.url), "utf8");
  assert.equal((src.match(/<Tile\b/g) ?? []).length, 1, "exactly one place creates wall tiles");
  assert.match(src, /tiles\.map\(\(t\) => <Tile key=\{t\.cam\.id\}/);
  assert.doesNotMatch(src, /(shown|parked)\.map\(\(c\) => <Tile/);
});

// Regression: with a saved view active (cameras 1-4), choosing Auto kept the view's camera list, so CAM-05 stayed hidden for good.
test("Auto -> 1 -> 4 -> Auto: the webcam stays in the list while hidden and is visible again in Auto, even with a saved view active", () => {
  for (const withView of [false, true]) {
    let s = withView ? ok(addView(emptyState(), "Gate", 4, [1, 2, 3, 4])).state : emptyState();
    const row = () => tileList(cams, s).find((t) => t.cam.id === 5);
    const trail: (boolean | undefined)[] = [];
    for (const l of [1, 4, 0] as const) { s = setLayout(s, l); trail.push(row()?.parked); }
    assert.deepEqual(trail, [true, true, false], `withView=${withView}: hidden in 1 and 4 but still in the list, visible in Auto`);
    assert.equal(s.activeId, null, "Auto leaves the saved view");
    assert.equal(arrange(cams, s).shown.length, 5);
  }
});

test("layouts 1/4/9/16 keep the active saved view; picking the view again restores its layout and cameras", () => {
  let s = ok(addView(emptyState(), "Gate", 4, [1, 2, 3, 4])).state;
  const id = s.activeId!;
  s = setLayout(s, 1);
  assert.equal(s.activeId, id);
  assert.deepEqual(arrange(cams, s).shown.map((c) => c.id), [1]);
  s = setLayout(s, 0);
  s = selectView(s, id);
  assert.deepEqual([s.layout, arrange(cams, s).shown.map((c) => c.id)], [4, [1, 2, 3, 4]]);
});

// Regression: leaving the Cameras page unmounted it, which stopped the browser webcam and told the server it was offline.
test("the Cameras page stays mounted (hidden) after it has been opened, and stops polling pictures while hidden", () => {
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  assert.match(app, /\(page === "cameras" \|\| camerasSeen\) && <div hidden=\{page !== "cameras"\}><Cameras [^>]*pageActive=\{page === "cameras"\}/);
  assert.doesNotMatch(app, /\{page === "cameras" && <Cameras/);
  const cams = readFileSync(new URL("../src/pages/Cameras.tsx", import.meta.url), "utf8");
  assert.match(cams, /paused=\{!pageActive\}/);
  assert.match(cams, /if \(!pageActive\) return; load\(\)/);
  const img = readFileSync(new URL("../src/components/LiveImage.tsx", import.meta.url), "utf8");
  assert.match(img, /else if \(was\.current\) next\(true\)/);  // a resumed picture starts polling again
});
