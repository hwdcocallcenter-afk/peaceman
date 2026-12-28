import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { HIDDEN_FROM_MENU, SECTIONS, visibleSections } from "../src/navModel.ts";

const src = (f: string) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
const app = src("App.tsx");
const NAV = [...app.matchAll(/\["(\w+)", "([^"]+)", (true|false), "\w+"\]/g)].map((m) => ({ key: m[1], label: m[2], admin: m[3] === "true" }));
const allKeys = new Set(NAV.map((n) => n.key));
const reviewer = new Set(NAV.filter((n) => !n.admin).map((n) => n.key));
const leavesOf = (s: ReturnType<typeof visibleSections>) => s.flatMap((x) => (x.page ? [{ page: x.page, label: x.label, view: undefined as string | undefined }] : (x.leaves ?? [])));

test("the menu has the eight sections in the approved order", () => {
  assert.deepEqual(SECTIONS.map((s) => s.label), ["Dashboard", "Live View", "Playback & Investigation", "Face Recognition", "Events & Alerts", "Devices", "Reports", "Administration & Settings"]);
  assert.deepEqual(SECTIONS.find((s) => s.id === "live")!.leaves!.map((l) => l.label), ["Camera Wall", "Single Camera"]);
  assert.deepEqual(SECTIONS.find((s) => s.id === "playback")!.leaves!.map((l) => l.label), ["Recordings & Timeline", "Video Investigation", "Snapshots / Image Archive", "Export Evidence"]);
  assert.deepEqual(SECTIONS.find((s) => s.id === "events")!.leaves!.map((l) => l.label), ["Event Center", "Alerts", "Incidents", "Notification Settings"]);
  assert.deepEqual(SECTIONS.find((s) => s.id === "devices")!.leaves!.map((l) => l.label), ["Sites", "Cameras", "NVR / Recorders", "Camera Groups"]);
  assert.deepEqual(SECTIONS.find((s) => s.id === "admin")!.leaves!.map((l) => l.label), ["Users & Roles", "Officers", "Audit Logs", "System Health", "Settings"]);
  assert.ok(NAV.length >= 16, "the page list in App.tsx was read");
});

test("every existing page is still reachable: nothing was removed, only moved", () => {
  const reachable = new Set([...leavesOf(visibleSections(allKeys)).map((l) => l.page), ...HIDDEN_FROM_MENU]);
  for (const k of allKeys) assert.ok(reachable.has(k), `${k} is reachable`);
  for (const l of leavesOf(SECTIONS)) assert.ok(allKeys.has(l.page), `${l.label} opens a page that exists`);
});

test("moved entries sit where the approved structure puts them", () => {
  const where = (page: string) => SECTIONS.find((s) => (s.leaves ?? []).some((l) => l.page === page))?.label;
  assert.equal(where("students"), "Face Recognition");
  assert.equal(where("investigations"), "Playback & Investigation");
  assert.equal(where("archive"), "Playback & Investigation");
  assert.equal(where("notifications"), "Events & Alerts");
  assert.equal(where("audit"), "Administration & Settings");
  assert.equal(where("health"), "Administration & Settings");
});

test("there are no duplicate menu entries", () => {
  const all = leavesOf(SECTIONS);
  const labels = all.map((l) => l.label.toLowerCase());
  assert.equal(new Set(labels).size, labels.length, "no label twice");
  const targets = all.map((l) => `${l.page}/${l.view ?? ""}`);
  assert.equal(new Set(targets).size, targets.length, "no page-and-view twice");
});

test("Manual Test is not in the menu but is kept as an administrator tool", () => {
  assert.deepEqual(HIDDEN_FROM_MENU, ["lab", "account"]);
  assert.match(app, /setPage\("account"\)[^]*?My account/, "My account opens from the user menu");
  assert.ok(!leavesOf(SECTIONS).some((l) => l.page === "lab"));
  assert.ok(NAV.find((n) => n.key === "lab")!.admin, "still administrator-only");
  assert.match(app, /<Lab \/>/, "the page itself is untouched");
});

test("roles: a reviewer sees only entries whose page a reviewer may open, and a hidden section disappears", () => {
  const rev = leavesOf(visibleSections(reviewer));
  for (const l of rev) assert.ok(!NAV.find((n) => n.key === l.page)!.admin, `${l.label} is not administrator-only`);
  const adm = leavesOf(visibleSections(allKeys));
  assert.ok(rev.length < adm.length && rev.every((r) => adm.some((a) => a.label === r.label)), "the reviewer's menu is a subset of the administrator's");
  for (const adminOnly of NAV.filter((n) => n.admin).map((n) => n.key)) assert.ok(!rev.some((l) => l.page === adminOnly), `${adminOnly} is not offered to a reviewer`);
  assert.ok(!visibleSections(new Set(["dashboard"])).some((s) => s.id === "faces"), "a section with nothing allowed is dropped");
});

test("direct links keep each role's permissions, and the menu has an icon-only mode", () => {
  assert.match(app, /fromHash[^]*?role === "admin" \|\| !entry\[2\]/, "#/page opens only pages the role may open");
  assert.match(app, /addEventListener\("hashchange", fromHash\)/);
  assert.match(app, /data-rail=\{rail \? "1" : undefined\}/);
  assert.match(app, /cctv\.nav\.rail/, "the collapsed state is remembered");
  const css = src("styles.css");
  assert.match(css, /\.vms \.shell > nav\[data-rail\] \{ width: 68px;/);
  assert.match(css, /\.vms nav \.sn-item span \{[^}]*white-space: normal;/, "a label wraps, it is never cut off");
  assert.doesNotMatch(css.slice(css.indexOf(".vms nav .sn-item span {")).split("}")[0], /text-overflow: ellipsis/);
});

test("views of existing pages: single camera uses Live View's own 1-panel layout, Export uses Playback's Local tab, Recorders opens the Devices panel", () => {
  assert.match(app, /view === "single" && st\.layout !== 1\) saveState\(store, setLayout\(st, 1\)\)/);
  assert.match(app, /const t = view === "export" \? "local" : "device"/);
  assert.match(app, /view === "recorders"[^]*?setDevicesOpen\(true\)/);
  assert.match(src("pages/Playback.tsx"), /initialTab = "device"/);
  assert.match(src("pages/LiveView.tsx"), /onLayout\?\.\(s\.layout\)/);
});
