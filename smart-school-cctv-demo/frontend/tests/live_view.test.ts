import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { SLOTS, buildTree, channelOf, defaultOrder, mediaName, channelDot, clear, columns, emptyState, loadState, open, openAll, pageCount, place, prune, saveState, setLayout, setPage, swap, visibleSlots } from "../src/liveView.ts";
import type { TreeCam } from "../src/liveView.ts";
import { fileStamp } from "../src/timefmt.ts";
import type { NvrDeviceInfo } from "../src/nvrMapping.ts";

const cam = (id: number, code: string, extra: Partial<TreeCam> = {}): TreeCam => ({ id, code, name: `Cam ${id}`, source_type: "ip", is_live: true, source_state: "LIVE", district: null, branch: { id: 1, name: "Main" }, ...extra });
const dev = (over: Partial<NvrDeviceInfo> = {}): NvrDeviceInfo => ({
  id: 1, name: "Main NVR", vendor: "dahua", host: "192.168.101.52", port: 554, http_port: 80, username: "admin", has_password: true, enabled: true,
  status: "online", status_message: "", channel_count: 8, last_checked_at: null, cameras: {},
  channels: Array.from({ length: 8 }, (_, i) => ({ channel: i + 1, title: "", state: "unknown" as const })), ...over,
});

test("layouts 1, 4, 9, 16 and 25 give square grids and pages", () => {
  assert.deepEqual([1, 4, 9, 16, 25].map((l) => columns(l as never)), [1, 2, 3, 4, 5]);
  const s = setLayout(emptyState(), 9);
  assert.deepEqual(visibleSlots(s), [0, 1, 2, 3, 4, 5, 6, 7, 8]);
  assert.deepEqual(visibleSlots(setPage(s, 1)), [9, 10, 11, 12, 13, 14, 15, 16, 17]);
  assert.equal(setPage(s, 99).page, Math.ceil(SLOTS / 9) - 1, "never past the last panel");
  assert.equal(setPage(s, -3).page, 0);
});

test("a camera is shown in one panel only: placing it again swaps the two panels", () => {
  let s = place(emptyState(), 0, 11);
  s = place(s, 1, 12);
  s = place(s, 1, 11);
  assert.deepEqual(s.slots.slice(0, 2), [12, 11]);
  assert.deepEqual(swap(s, 0, 1).slots.slice(0, 2), [11, 12]);
  assert.equal(clear(s, 0).slots[0], null);
});

test("double-clicking a camera uses the selected empty panel, else the first free one, and never duplicates it", () => {
  let s = setLayout(emptyState(), 4);
  let r = open(s, 7, 2);
  assert.equal(r.slot, 2);
  s = r.state;
  r = open(s, 8, 2);  // selected panel is busy: first free
  assert.equal(r.slot, 0);
  s = r.state;
  r = open(s, 7, 3);  // already shown
  assert.equal(r.slot, 2);
  assert.equal(r.state.slots.filter((x) => x === 7).length, 1);
});

test("opening all channels of a recorder fills the panels in order and picks a big enough layout", () => {
  const s = openAll(setLayout(emptyState(), 4), [1, 2, 3, 4, 5, 6, 7, 8]);
  assert.deepEqual(s.slots.slice(0, 8), [1, 2, 3, 4, 5, 6, 7, 8]);
  assert.equal(s.layout, 9);
  assert.equal(pageCount(s), 1);
  assert.equal(openAll(setLayout(emptyState(), 1), Array.from({ length: 16 }, (_, i) => i + 1)).layout, 16);
});

test("panels of deleted cameras are emptied; the layout is remembered per browser and survives a broken store", () => {
  const s = prune(place(place(emptyState(), 0, 1), 1, 99), new Set([1]));
  assert.deepEqual(s.slots.slice(0, 2), [1, null]);
  const mem = new Map<string, string>();
  const store = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => { mem.set(k, v); } };
  saveState(store, { ...setLayout(s, 16), fit: "stretch" });
  const back = loadState(store);
  assert.equal(back.layout, 16);
  assert.equal(back.fit, "stretch");
  assert.equal(back.slots[0], 1);
  assert.doesNotMatch([...mem.values()].join(""), /password|rtsp|192\.168/, "only ids and the layout are stored");
  const broken = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
  assert.equal(loadState(broken).layout, 16, "default: 16 panels, as in the approved design");
  saveState(broken, s);  // does not throw
  mem.set("cctv.liveview.v1", "{not json");
  assert.equal(loadState(store).layout, 16);
});

test("the tree lists every channel of each recorder, including empty ones, then the cameras on no recorder", () => {
  const cams = [cam(1, "CAM-01"), cam(2, "CAM-02", { is_live: false, source_state: "DISCONNECTED" }), cam(5, "CAM-05", { source_type: "webcam", is_live: false, source_state: "DISCONNECTED" })];
  const d = dev({ cameras: { "1": { id: 1, code: "CAM-01", name: "Cam 1" }, "3": { id: 2, code: "CAM-02", name: "Cam 2" } },
    channels: [{ channel: 1, title: "Gate", state: "online" }, { channel: 2, title: "", state: "empty" }, { channel: 3, title: "", state: "online" },
      { channel: 4, title: "", state: "offline" }, ...[5, 6, 7, 8].map((n) => ({ channel: n, title: "", state: "unknown" as const }))] });
  const t = buildTree([d], cams);
  assert.equal(t.devices[0].channels.length, 8);
  assert.deepEqual(t.devices[0].channels.slice(0, 4).map((c) => [c.label, c.dot]), [["CAM-01 Cam 1", "online"], ["Channel 2", "empty"], ["CAM-02 Cam 2", "offline"], ["Channel 4", "offline"]]);
  assert.deepEqual(t.others.map((c) => c.code), ["CAM-05"], "the webcam is not on a recorder");
  assert.equal(buildTree([d], cams, "cam-02").devices[0].channels.length, 1, "search filters the tree");
  assert.equal(buildTree([d], cams, "webcam-not-there").devices.length, 0);
});

test("a channel is never shown online without evidence", () => {
  assert.equal(channelDot({ channel: 1, title: "", state: "unknown" }, null), "unknown");
  assert.equal(channelDot({ channel: 1, title: "", state: "online", picture: "no_answer" }, null), "offline");
  assert.equal(channelDot({ channel: 1, title: "", state: "unknown", picture: "no_stream" }, null), "empty");
  assert.equal(channelDot({ channel: 1, title: "", state: "online", picture: "available" }, null), "online");
  assert.equal(channelDot(undefined, cam(1, "CAM-01", { is_live: false, source_state: "DISCONNECTED" })), "offline");
});

test("Live View is in the menu, the webcam is never streamed from the server there, and full screen and drag-and-drop are wired", () => {
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  assert.match(app, /\["live", "Live View", false,/);
  const page = readFileSync(new URL("../src/pages/LiveView.tsx", import.meta.url), "utf8");
  assert.match(page, /cam\.source_type === "webcam"\s*\? <div className="lv-empty">/);
  assert.match(page, /requestFullscreen/);
  assert.match(page, /onDrop=\{\(e\) => drop\(slot, e\)\}/);
  assert.match(page, /onDoubleClick=\{\(\) => setMaxed\(maxed == null \? slot : null\)\}/);
  assert.doesNotMatch(page, /(device|d)\??\.password\b/, "a recorder's password is never read back from the server");
  assert.match(page, /\.\.\.\(f\.password \? \{ password: f\.password \} : \{\}\)/, "a blank password field keeps the saved one");
});

test("first visit: recorder channels in channel order, then the other connected cameras; CH labels come from the recorder", () => {
  const d = dev({ cameras: { "3": { id: 2, code: "CAM-02", name: "x" }, "1": { id: 1, code: "CAM-01", name: "x" }, "5": { id: 3, code: "CAM-03", name: "x" } } });
  const cams = [cam(1, "CAM-01"), cam(2, "CAM-02"), cam(3, "CAM-03"), cam(4, "CAM-04", { source_type: "none" }), cam(5, "CAM-05", { source_type: "webcam" })];
  assert.deepEqual(defaultOrder([d], cams), [1, 2, 3, 5], "unconnected CAM-04 is left out");
  assert.deepEqual([...channelOf([d]).entries()].sort(), [[1, 1], [2, 3], [3, 5]]);
  assert.equal(emptyState().layout, 16);
});

test("snapshot and recording files are named after the camera and the time", () => {
  assert.equal(mediaName("CAM-01", fileStamp(new Date(Date.UTC(2026, 9, 30, 5, 5, 9)), "Africa/Mogadishu"), "jpg"), "CAM-01_20261030-080509.jpg", "in the display zone (UTC+3)");
  assert.equal(mediaName("CAM/../x", "20260102-030405", "webm"), "CAM____x_20260102-030405.webm");
});

test("the crop scale is remembered like the others", () => {
  const mem = new Map<string, string>();
  const store = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => { mem.set(k, v); } };
  saveState(store, { ...emptyState(), fit: "crop" });
  assert.equal(loadState(store).fit, "crop");
});

const app = () => readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const page = () => readFileSync(new URL("../src/pages/LiveView.tsx", import.meta.url), "utf8");
const css = () => readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");

test("the hamburger opens and closes the whole main menu; Live View starts with it hidden", () => {
  const a = app();
  assert.match(a, /const \[navOpen, setNavOpen\] = useState\(true\)/);
  assert.match(a, /className="tb-burger"[^>]*aria-expanded=\{navOpen\} aria-controls="main-nav"[^]*?onClick=\{\(\) => setNavOpen\(\(v\) => !v\)\}/);
  assert.match(a, /<nav id="main-nav" aria-label="Main" className=\{navOpen \? "" : "closed"\}/);
  assert.match(a, /if \(page === "live"\) setNavOpen\(false\)/);
  assert.match(a, /NAV\.filter\(\(\[, , adminOnly\]\) => role === "admin" \|\| !adminOnly\)/, "every entry and its permission rule is kept");
  assert.match(css(), /\.shell > nav\.closed \{ width: 0;[^}]*visibility: hidden;/, "hidden completely: no empty space, not reachable by keyboard");
});

test("the Devices button toggles a temporary panel that is independent of the main menu", () => {
  const a = app();
  assert.match(a, /\{onLive && <button className="tb-devices" data-devices-toggle aria-expanded=\{devicesOpen\}[^]*?onClick=\{\(\) => setDevicesOpen\(\(v\) => !v\)\}/);
  assert.doesNotMatch(a.slice(a.indexOf("tb-burger"), a.indexOf("tb-burger") + 400), /setDevicesOpen/, "the hamburger never touches the Devices panel");
  const p = page();
  assert.match(p, /\{devicesOpen && <div ref=\{panel\} id="lv-devices"/, "rendered only while open: no permanent second sidebar");
  assert.doesNotMatch(p, /<aside|lv-side"|lv-side \$/, "the old permanent sidebar is gone");
  assert.match(p, /document\.addEventListener\("mousedown", out\)/, "closes on an outside click");
  assert.match(p, /e\.key === "Escape" && !form && !discover\) onDevicesOpen\(false\)/, "closes on Escape");
  assert.match(p, /t\.closest\?\.\("\[data-devices-toggle\]"\)/, "the header button toggles instead of closing and reopening");
  assert.match(p, /\+ Add Recorder/);
  assert.match(css(), /\.lv-devices \{ position: absolute;/, "overlays the grid instead of shrinking it");
});

test("the Live View header has no voice controls; they stay on every other page; the bell shows the count", () => {
  const a = app();
  assert.match(a, /\{!onLive && <>\{\/\* voice settings[^]*?Say names[^]*?Test voice[^]*?tb-volume[^]*?<\/div><\/>\}/);
  assert.match(a, /<span className="tb-count" aria-hidden="true">\{pending > 99 \? "99\+" : pending\}<\/span>/);
  assert.match(a, /SmartCamira/);  // the Login card shows the product name; owner changed it from "Smart School CCTV" to "SmartCamira"
  assert.match(a, /className=\{`tb-livechip/);
});

test("the toolbar controls do real work: scale, crop, snapshot, recording, layouts, full screen", () => {
  const p = page();
  assert.match(p, /<option value="original">Original Scale<\/option><option value="stretch">Stretch<\/option>/);
  assert.match(p, /c\.toBlob\(\(b\) => \{ if \(b\) \{ download\(b, mediaName\(selCam\.code, fileStamp\(\), "jpg"\)\)/, "snapshot saves the picture");
  assert.match(p, /new MediaRecorder\(c\.captureStream\(10\)/, "recording records the panel");
  assert.match(p, /mr\.onstop = \(\) => \{[^]*?download\(new Blob\(chunks/, "and saves it when stopped");
  assert.match(p, /LV_LAYOUTS\.map\(\(l\) => <button key=\{l\} className=\{`lv-lay/);
  assert.match(p, /el\.requestFullscreen/);
  assert.match(p, /<span className="lv-ch">CH \{ch\}<\/span>/, "channel numbers on each panel");
});

test("Live View fills an empty workspace with the cameras, but never touches a grid the operator arranged", async () => {
  const { needsFill, saveState: save, emptyState: empty, place: put } = await import("../src/liveView.ts");
  const mem = () => { const m = new Map<string, string>(); return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v); } }; };
  assert.equal(needsFill(null), true, "no storage: first visit");
  const first = mem();
  assert.equal(needsFill(first), true, "first visit");
  save(first, empty());
  assert.equal(needsFill(first), true, "a remembered grid with nothing in it is filled again");
  save(first, put(empty(), 3, 7));
  assert.equal(needsFill(first), false, "one camera in the grid: the operator's own arrangement stays");
  const page = readFileSync(new URL("../src/pages/LiveView.tsx", import.meta.url), "utf8");
  assert.match(page, /const fresh = useRef\(needsFill\(store\(\)\)\)/);
});
