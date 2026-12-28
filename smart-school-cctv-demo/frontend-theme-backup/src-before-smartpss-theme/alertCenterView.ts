// Pure helpers for the Alert Center page (summary counts, search, pagination), tested without a browser.
// Every number comes from the alerts the API returned: nothing here invents or estimates an operational count.
import type { AlertRec } from "./api";

/** Alert statuses grouped for the summary cards. "In review" = someone has taken it up but not finished; "Reviewed" = a person has closed it. */
export const IN_REVIEW = ["acknowledged", "escalated"];
export const REVIEWED = ["reviewed", "confirmed", "dismissed", "resolved", "false_positive"];

export interface Summary { pending: number; inReview: number; reviewed: number; total: number }

export function summaryCounts(list: { status: string }[]): Summary {
  let pending = 0, inReview = 0, reviewed = 0;
  for (const a of list) {
    if (a.status === "pending") pending += 1;
    else if (IN_REVIEW.includes(a.status)) inReview += 1;
    else if (REVIEWED.includes(a.status)) reviewed += 1;
  }
  return { pending, inReview, reviewed, total: list.length };
}

/** The API returns at most this many alerts per request, so a count that reaches it is "at least". */
export const API_ALERT_LIMIT = 300;
export const countText = (n: number, total: number): string => (total >= API_ALERT_LIMIT ? `${n}+` : String(n));

export const statusText = (s: string): string => (s === "false_positive" ? "false positive" : s);

/** Everything the search box looks at: the same fields the table shows. */
export function searchText(a: AlertRec, kindLabel: string, headline: string): string {
  const e = a.event;
  return [headline, kindLabel, e.student?.full_name, e.student?.student_code, e.registered_branch?.name, e.camera.code, e.camera.name, e.camera.district,
    e.observed_branch.name, statusText(a.status), a.status].filter(Boolean).join(" ").toLowerCase();
}

export function matchesSearch(haystack: string, query: string): boolean {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return words.every((w) => haystack.includes(w));  // every word must appear somewhere
}

/** Which alert the details panel shows. A selection the user made stays while that alert is still on the displayed page; otherwise (first
 *  load, a filter, a search, another page, a refresh that dropped it) the first displayed alert is selected, and an empty list selects nothing.
 *  Selecting only changes what is shown: it never reviews, acknowledges or changes an alert. */
export function resolveSelection(current: number | null, visibleIds: number[]): number | null {
  if (current !== null && visibleIds.includes(current)) return current;
  return visibleIds.length ? visibleIds[0] : null;
}

export const PAGE_SIZES = [10, 25, 50] as const;

export interface Pager<T> { items: T[]; page: number; pages: number; from: number; to: number; total: number }

export function paginate<T>(all: T[], page: number, size: number): Pager<T> {
  const pages = Math.max(1, Math.ceil(all.length / size));
  const p = Math.min(Math.max(1, page), pages);
  const start = (p - 1) * size;
  return { items: all.slice(start, start + size), page: p, pages, from: all.length ? start + 1 : 0, to: Math.min(all.length, start + size), total: all.length };
}

/** Page buttons to show: first, last, and the neighbours of the current page, with gaps marked as null. */
export function pageButtons(page: number, pages: number): (number | null)[] {
  const keep = new Set([1, pages, page - 1, page, page + 1].filter((n) => n >= 1 && n <= pages));
  const out: (number | null)[] = [];
  let last = 0;
  for (const n of [...keep].sort((a, b) => a - b)) {
    if (n - last > 1) out.push(null);
    out.push(n);
    last = n;
  }
  return out;
}

/** Tone of a status badge: amber pending, blue in review, green reviewed, red only for escalated, muted for dismissed. */
export function statusTone(s: string): "pending" | "review" | "done" | "critical" | "muted" {
  if (s === "pending") return "pending";
  if (s === "escalated") return "critical";
  if (s === "acknowledged") return "review";
  if (s === "dismissed" || s === "false_positive") return "muted";
  return "done";
}
