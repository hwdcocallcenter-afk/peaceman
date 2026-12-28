import test from "node:test";
import assert from "node:assert/strict";
import { matchesSearch, paginate, resolveSelection, searchText } from "../src/alertCenterView.ts";

// A tiny model of the Alert Center: what is displayed is the searched list, cut to one page; the selection is settled the way the page does
// (derive the active alert from what is displayed, then keep it as the selection).
interface A { id: number; status: string; name: string }
class Page {
  sel: number | null = null;
  list: A[] = [];
  search = "";
  page = 1;
  size = 10;
  get shown() { return this.search ? this.list.filter((a) => matchesSearch(searchText(alertOf(a), "Cross-site warning", `${a.name} was seen`), this.search)) : this.list; }
  get visible() { return paginate(this.shown, this.page, this.size).items.map((a) => a.id); }
  settle() { const next = resolveSelection(this.sel, this.visible); this.sel = next; return next; }
  load(list: A[]) { this.list = list; return this.settle(); }
  click(id: number) { assert.ok(this.visible.includes(id), "only a displayed alert can be clicked"); this.sel = id; return this.settle(); }
  setSearch(s: string) { this.search = s; this.page = 1; return this.settle(); }
  goto(p: number) { this.page = paginate(this.shown, p, this.size).page; return this.settle(); }
}
const alertOf = (a: A) => ({ status: a.status, event: { student: { full_name: a.name, student_code: "X" }, registered_branch: { name: "Hillcrest" },
  camera: { code: "CAM-05", name: "Cafeteria", district: "Heliwaa" }, observed_branch: { name: "Riverside" } } }) as never;
const make = (n: number, from = 1): A[] => Array.from({ length: n }, (_, i) => ({ id: from + i, status: "pending", name: (from + i) % 2 ? "Ava" : "Zara" }));

test("the first displayed alert is selected as soon as the alerts have loaded", () => {
  const p = new Page();
  assert.equal(p.settle(), null);  // still loading: nothing to select, nothing shown
  assert.equal(p.load(make(25)), 1);
});

test("clicking another alert switches to it", () => {
  const p = new Page();
  p.load(make(25));
  assert.equal(p.click(4), 4);
  assert.equal(p.click(2), 2);
});

test("an automatic refresh never overrides the user's selection", () => {
  const p = new Page();
  p.load(make(25));
  p.click(4);
  assert.equal(p.load(make(25)), 4);                       // same alerts again
  assert.equal(p.load([{ id: 99, status: "pending", name: "Ava" }, ...make(25)].slice(0, 26)), 4);  // a new alert arrived at the top
  assert.equal(p.load(make(25).map((a) => (a.id === 4 ? { ...a, status: "reviewed" } : a))), 4);    // its status changed
});

test("if a refresh removes the selected alert, the first displayed alert is selected", () => {
  const p = new Page();
  p.load(make(25));
  p.click(4);
  assert.equal(p.load(make(25).filter((a) => a.id !== 4)), 1);
});

test("searching keeps the selection if it is still displayed, otherwise selects the first match", () => {
  const p = new Page();
  p.load(make(25));
  p.click(3);                                              // Ava
  assert.equal(p.setSearch("ava"), 3);                     // still matches
  assert.equal(p.setSearch("zara"), 2);                    // no longer matches: first Zara
  assert.equal(p.setSearch(""), 2);                        // clearing the search keeps what is selected and displayed
});

test("changing page selects the first alert of the new page; a selection on the page you stay on is kept", () => {
  const p = new Page();
  p.load(make(25));
  p.click(5);
  assert.equal(p.goto(2), 11);
  assert.equal(p.click(14), 14);
  assert.equal(p.goto(3), 21);
  assert.equal(p.goto(1), 1);
  p.size = 25;
  assert.equal(p.goto(1), 1);
  p.click(17);
  p.size = 50;
  assert.equal(p.settle(), 17);                            // a bigger page still shows it
});

test("an empty list clears the selection, and a later load selects the first alert again", () => {
  const p = new Page();
  p.load(make(5));
  p.click(3);
  assert.equal(p.load([]), null);
  assert.equal(p.load(make(5)), 1);
  assert.equal(p.setSearch("nobody-at-all"), null);
});

test("selecting is only a choice of what to show: the helper changes no alert", () => {
  const list = make(5);
  const before = JSON.stringify(list);
  const p = new Page();
  p.load(list);
  p.click(3);
  p.goto(1);
  assert.equal(JSON.stringify(list), before);
  assert.equal(resolveSelection(null, []), null);
  assert.equal(resolveSelection(7, [7]), 7);
  assert.equal(resolveSelection(8, [7, 9]), 7);
});
