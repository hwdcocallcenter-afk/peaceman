// Camera wall layouts and saved views. Browser-local only: a view is a name, a layout and camera ids. It never holds an address, a password
// or any other camera setting, and nothing here is sent to the server.

export const LAYOUTS = [1, 4, 9, 16] as const;
export type Layout = (typeof LAYOUTS)[number];
/** 0 = automatic: the wall as it always was (every camera, as many columns as fit). */
export type LayoutChoice = Layout | 0;

export interface SavedView { id: string; name: string; layout: Layout; cameraIds: number[] }
export interface ViewState { views: SavedView[]; activeId: string | null; layout: LayoutChoice }

export const STORAGE_KEY = "cctv.camera-views.v1";
export const MAX_VIEWS = 20;
export const MAX_NAME = 40;
export const MAX_CAMERAS = 64;

export const emptyState = (): ViewState => ({ views: [], activeId: null, layout: 0 });

const isLayout = (n: unknown): n is Layout => LAYOUTS.some((l) => l === n);
const cleanName = (s: string): string => s.replace(/\s+/g, " ").trim();

function cleanView(v: unknown): SavedView | null {
  if (!v || typeof v !== "object") return null;
  const o = v as Record<string, unknown>;
  if (typeof o.id !== "string" || !o.id || o.id.length > 40 || typeof o.name !== "string" || !isLayout(o.layout) || !Array.isArray(o.cameraIds)) return null;
  const name = cleanName(o.name).slice(0, MAX_NAME);
  if (!name) return null;
  const ids: number[] = [];
  for (const x of o.cameraIds) if (Number.isInteger(x) && (x as number) > 0 && !ids.includes(x as number) && ids.length < MAX_CAMERAS) ids.push(x as number);
  return { id: o.id, name, layout: o.layout, cameraIds: ids };
}

/** Whatever the browser had stored, reduced to something safe. Anything unreadable gives the default wall. */
export function parseStored(raw: string | null): ViewState {
  if (!raw) return emptyState();
  let data: unknown;
  try { data = JSON.parse(raw); } catch { return emptyState(); }
  if (!data || typeof data !== "object" || (data as Record<string, unknown>).version !== 1) return emptyState();
  const d = data as Record<string, unknown>;
  const views: SavedView[] = [];
  if (Array.isArray(d.views)) {
    for (const x of d.views) {
      const v = cleanView(x);
      if (v && !views.some((w) => w.id === v.id) && views.length < MAX_VIEWS) views.push(v);
    }
  }
  const activeId = typeof d.activeId === "string" && views.some((v) => v.id === d.activeId) ? d.activeId : null;
  const layout: LayoutChoice = d.layout === 0 || isLayout(d.layout) ? (d.layout as LayoutChoice) : 0;
  return { views, activeId, layout };
}

export const serialize = (s: ViewState): string => JSON.stringify({ version: 1, views: s.views, activeId: s.activeId, layout: s.layout });

interface Store { getItem(k: string): string | null; setItem(k: string, v: string): void }
export function loadState(store: Store | null): ViewState {
  try { return parseStored(store ? store.getItem(STORAGE_KEY) : null); } catch { return emptyState(); }  // storage may be blocked
}
export function saveState(store: Store | null, s: ViewState): boolean {
  try { store?.setItem(STORAGE_KEY, serialize(s)); return !!store; } catch { return false; }  // the choice then lasts for this page only
}
export function browserStore(): Store | null {
  try { return typeof window !== "undefined" ? window.localStorage : null; } catch { return null; }
}

export type Change = { ok: true; state: ViewState; id?: string } | { ok: false; error: string };

export function nameProblem(s: ViewState, raw: string, exceptId?: string): string | null {
  const name = cleanName(raw);
  if (!name) return "Give the view a name.";
  if (name.length > MAX_NAME) return `The name can have at most ${MAX_NAME} characters.`;
  if (s.views.some((v) => v.id !== exceptId && v.name.toLowerCase() === name.toLowerCase())) return "A view with that name already exists.";
  return null;
}

export function newId(s: ViewState, rnd: () => number = Math.random): string {
  for (;;) {
    const id = "v" + Math.floor(rnd() * 36 ** 6).toString(36).padStart(6, "0");
    if (!s.views.some((v) => v.id === id)) return id;
  }
}

export function addView(s: ViewState, name: string, layout: Layout, cameraIds: number[], rnd?: () => number): Change {
  const problem = nameProblem(s, name);
  if (problem) return { ok: false, error: problem };
  if (s.views.length >= MAX_VIEWS) return { ok: false, error: `You can keep at most ${MAX_VIEWS} views. Delete one first.` };
  if (!cameraIds.length) return { ok: false, error: "Choose at least one camera for the view." };
  const id = newId(s, rnd);
  const view = cleanView({ id, name, layout, cameraIds });
  if (!view) return { ok: false, error: "That view could not be saved." };
  return { ok: true, id, state: { ...s, views: [...s.views, view], activeId: id, layout } };
}

export function updateView(s: ViewState, id: string, layout: Layout, cameraIds: number[]): Change {
  const v = s.views.find((x) => x.id === id);
  if (!v) return { ok: false, error: "That view no longer exists." };
  if (!cameraIds.length) return { ok: false, error: "Choose at least one camera for the view." };
  const next = cleanView({ ...v, layout, cameraIds });
  if (!next) return { ok: false, error: "That view could not be saved." };
  return { ok: true, state: { ...s, views: s.views.map((x) => (x.id === id ? next : x)), layout } };
}

export function renameView(s: ViewState, id: string, name: string): Change {
  if (!s.views.some((v) => v.id === id)) return { ok: false, error: "That view no longer exists." };
  const problem = nameProblem(s, name, id);
  if (problem) return { ok: false, error: problem };
  return { ok: true, state: { ...s, views: s.views.map((v) => (v.id === id ? { ...v, name: cleanName(name) } : v)) } };
}

export function deleteView(s: ViewState, id: string): ViewState {
  return { ...s, views: s.views.filter((v) => v.id !== id), activeId: s.activeId === id ? null : s.activeId };
}

export function selectView(s: ViewState, id: string | null): ViewState {
  const v = id ? s.views.find((x) => x.id === id) : undefined;
  return v ? { ...s, activeId: v.id, layout: v.layout } : { ...s, activeId: null };
}

/** Auto means the whole wall, as it always was: it also leaves any saved view, otherwise that view's camera list would keep hiding cameras
 *  (a webcam outside the view stayed hidden after choosing Auto). Layouts 1/4/9/16 keep the active view and only cap how many tiles show. */
export function setLayout(s: ViewState, layout: LayoutChoice): ViewState { return layout === 0 ? { ...s, layout, activeId: null } : { ...s, layout }; }

interface Cam { id: number; source_type: string }

/** Which cameras are on the wall. `shown` keeps the order of the view; a deleted camera is simply not there. The layout caps how many tiles show.
 *  `parked` are hidden browser webcams: their tile stays mounted (out of sight) so the webcam capture and scanning carry on. */
export function arrange<C extends Cam>(cams: C[], s: ViewState): { shown: C[]; parked: C[]; missing: number } {
  const view = s.activeId ? s.views.find((v) => v.id === s.activeId) : undefined;
  let chosen: C[];
  let missing = 0;
  if (view) {
    chosen = [];
    for (const id of view.cameraIds) {
      const c = cams.find((x) => x.id === id);
      if (c) chosen.push(c); else missing += 1;
    }
  } else chosen = cams.slice();
  const cap = s.layout || (view ? view.layout : 0);
  const shown = cap ? chosen.slice(0, cap) : chosen;
  const parked = cams.filter((c) => c.source_type === "webcam" && !shown.includes(c));
  return { shown, parked, missing };
}

/** Every tile that must stay mounted, in ONE list: the shown cameras, then the hidden browser webcams (`parked`). Render this list with `key=camera id`.
 *  Rendering `shown` and `parked` as two separate lists makes React unmount a webcam tile the moment it moves from one to the other, which stops the
 *  webcam (that was the layout 1/4 bug). In one keyed list the tile is only re-ordered and hidden, so its camera stream and scanning carry on. */
export function tileList<C extends Cam>(cams: C[], s: ViewState): { cam: C; parked: boolean }[] {
  const a = arrange(cams, s);
  return [...a.shown.map((cam) => ({ cam, parked: false })), ...a.parked.map((cam) => ({ cam, parked: true }))];
}

/** Columns on a wide screen; the style sheet reduces them on narrow screens. 0 (automatic) keeps the original auto-fill grid. */
export const columnsFor = (layout: LayoutChoice): number => (layout === 0 ? 0 : Math.round(Math.sqrt(layout)));
export const layoutLabel = (l: LayoutChoice): string => (l === 0 ? "Auto" : String(l));
