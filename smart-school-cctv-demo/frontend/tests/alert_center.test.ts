import test from "node:test";
import assert from "node:assert/strict";
import { API_ALERT_LIMIT, countText, matchesSearch, pageButtons, paginate, searchText, statusText, statusTone, summaryCounts } from "../src/alertCenterView.ts";

const alert = (status: string, over: Record<string, unknown> = {}) => ({
  id: 1, kind: "cross_branch", status, reviewer: null, notes: "", reviewed_at: null, created_at: "",
  event: { student: { full_name: "Ava Thornton", student_code: "DEMO-1001" }, registered_branch: { name: "Hillcrest Campus" },
    camera: { code: "CAM-05", name: "Cafeteria", district: "Heliwaa" }, observed_branch: { name: "Riverside Campus" } }, ...over,
}) as never;

test("summary cards count only what the API returned, grouped by status", () => {
  const list = ["pending", "pending", "acknowledged", "escalated", "reviewed", "confirmed", "dismissed", "resolved", "false_positive"].map((s) => ({ status: s }));
  assert.deepEqual(summaryCounts(list), { pending: 2, inReview: 2, reviewed: 5, total: 9 });
  assert.deepEqual(summaryCounts([]), { pending: 0, inReview: 0, reviewed: 0, total: 0 });
});

test("a count from a full page of results is shown as 'at least'", () => {
  assert.equal(countText(12, 40), "12");
  assert.equal(countText(120, API_ALERT_LIMIT), "120+");
});

test("search looks at the fields the table shows, every word must match", () => {
  const h = searchText(alert("pending"), "Cross-site warning", "Ava ayaa ka muuqday Kaamirada 5");
  for (const q of ["ava", "DEMO-1001", "cafeteria", "heliwaa", "hillcrest", "riverside", "cross-site", "pending", "kaamirada", "ava cafeteria"]) assert.ok(matchesSearch(h, q), q);
  assert.ok(!matchesSearch(h, "library"));
  assert.ok(!matchesSearch(h, "ava library"));
  assert.ok(matchesSearch(h, "   "));  // an empty search shows everything
  assert.ok(matchesSearch(searchText(alert("false_positive"), "x", "y"), "false positive"));
});

test("pagination never loses an alert and clamps the page", () => {
  const all = Array.from({ length: 23 }, (_, i) => i + 1);
  const p1 = paginate(all, 1, 10), p3 = paginate(all, 3, 10);
  assert.deepEqual([p1.items.length, p1.pages, p1.from, p1.to], [10, 3, 1, 10]);
  assert.deepEqual([p3.items, p3.from, p3.to], [[21, 22, 23], 21, 23]);
  assert.equal(paginate(all, 99, 10).page, 3);
  assert.equal(paginate(all, 0, 10).page, 1);
  assert.deepEqual(paginate([], 1, 10), { items: [], page: 1, pages: 1, from: 0, to: 0, total: 0 });
  assert.deepEqual([1, 2, 3].flatMap((n) => paginate(all, n, 10).items), all);
  assert.equal(paginate(all, 1, 50).pages, 1);
});

test("page buttons show the ends and the neighbours of the current page", () => {
  assert.deepEqual(pageButtons(1, 2), [1, 2]);
  assert.deepEqual(pageButtons(1, 1), [1]);
  assert.deepEqual(pageButtons(5, 10), [1, null, 4, 5, 6, null, 10]);
  assert.deepEqual(pageButtons(2, 5), [1, 2, 3, null, 5]);
});

test("status colours: amber pending, blue in review, green reviewed, red only for escalated", () => {
  assert.equal(statusTone("pending"), "pending");
  assert.equal(statusTone("acknowledged"), "review");
  for (const s of ["reviewed", "confirmed", "resolved"]) assert.equal(statusTone(s), "done");
  assert.equal(statusTone("escalated"), "critical");
  assert.equal(statusTone("dismissed"), "muted");
  assert.equal(statusTone("false_positive"), "muted");
  assert.equal(statusText("false_positive"), "false positive");
});
