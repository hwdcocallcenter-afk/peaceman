// Pure helpers for the Live View page (SmartPSS-style device tree + video grid), tested without a browser. No addresses or passwords here.
import type { DeviceChannel, NvrDeviceInfo } from "./nvrMapping";

export const LV_LAYOUTS = [1, 4, 9, 16, 25] as const;
export type LvLayout = (typeof LV_LAYOUTS)[number];
export const SLOTS = 64;  // panels across all pages
export type Fit = "original" | "stretch" | "crop";  // crop: fill the panel, cutting the edges
/** order "auto": the panels follow the camera numbers (CAM-01, CAM-02, ...) and are re-arranged by themselves when cameras appear or go; "manual": the operator's own arrangement,
 *  which is never touched until "Sort by camera number" is pressed. */
export type Order = "auto" | "manual";
export interface LvState { layout: LvLayout; slots: (number | null)[]; page: number; fit: Fit; order: Order }

export const emptyState = (): LvState => ({ layout: 16, slots: Array(SLOTS).fill(null), page: 0, fit: "original", order: "auto" });
export const columns = (layout: LvLayout): number => Math.round(Math.sqrt(layout));
export const pageCount = (s: LvState): number => {
  const last = s.slots.reduce<number>((m, v, i) => (v != null ? i : m), -1);
  return Math.max(1, Math.min(Math.ceil(SLOTS / s.layout), Math.ceil((last + 1) / s.layout)));
};
/** The slot indexes on the current page. */
export const visibleSlots = (s: LvState): number[] => Array.from({ length: s.layout }, (_, i) => s.page * s.layout + i).filter((i) => i < SLOTS);

export function setLayout(s: LvState, layout: LvLayout): LvState {
  return { ...s, layout, page: 0 };
}
export function setPage(s: LvState, page: number): LvState {
  return { ...s, page: Math.max(0, Math.min(page, Math.ceil(SLOTS / s.layout) - 1)) };
}

/** Put a camera in a panel. A camera is shown once: if it is already in another panel the two panels swap. */
export function place(s: LvState, slot: number, camId: number): LvState {
  const slots = s.slots.slice();
  const from = slots.indexOf(camId);
  if (from === slot) return s;
  if (from >= 0) slots[from] = slots[slot];
  slots[slot] = camId;
  return { ...s, slots, order: "manual" };
}
export function swap(s: LvState, a: number, b: number): LvState {
  if (a === b) return s;
  const slots = s.slots.slice();
  [slots[a], slots[b]] = [slots[b], slots[a]];
  return { ...s, slots, order: "manual" };
}
export function clear(s: LvState, slot: number): LvState {
  const slots = s.slots.slice();
  slots[slot] = null;
  return { ...s, slots, order: "manual" };
}
/** Double-clicking a camera: the selected panel if it is free, else the first free panel on this page, else the selected panel. Already shown:
 *  jump to its page instead of showing it twice. */
export function open(s: LvState, camId: number, selected: number | null): { state: LvState; slot: number } {
  const at = s.slots.indexOf(camId);
  if (at >= 0) return { state: { ...s, page: Math.floor(at / s.layout) }, slot: at };
  const vis = visibleSlots(s);
  const sel = selected != null && vis.includes(selected) ? selected : null;
  const slot = sel != null && s.slots[sel] == null ? sel : vis.find((i) => s.slots[i] == null) ?? sel ?? vis[0];
  return { state: place(s, slot, camId), slot };
}
/** Fill the panels with these cameras in order (from the first panel), e.g. "open all channels of this recorder". */
export function openAll(s: LvState, camIds: number[]): LvState {
  const slots = Array(SLOTS).fill(null) as (number | null)[];
  camIds.slice(0, SLOTS).forEach((id, i) => { slots[i] = id; });
  const need = LV_LAYOUTS.find((l) => l >= Math.min(camIds.length, 25)) ?? 25;
  return { ...s, slots, page: 0, layout: Math.max(s.layout, need) as LvLayout, order: "auto" };
}
/** The number in a camera ID ("CAM-07" -> 7). An ID without a number sorts after all numbered ones. */
export const codeNo = (code: string): number => { const m = /(\d+)(?!.*\d)/.exec(code); return m ? Number(m[1]) : Number.POSITIVE_INFINITY; };
/** Camera IDs in numeric order: CAM-02 before CAM-10 (not text order), ties and unnumbered IDs by text. */
export const compareCodes = (a: string, b: string): number => (codeNo(a) - codeNo(b) || a.localeCompare(b)) || 0;
/** Apply the automatic order. A manual arrangement is returned untouched (unless `fresh`: an empty or first-visit grid is always filled); an automatic one is rebuilt
 *  only when the wanted list differs, so a camera that appears is inserted at its numeric place and nothing else changes identity. */
export function arrange(s: LvState, want: number[], fresh = false): LvState {
  if (!want.length || (!fresh && s.order !== "auto")) return s;
  const same = want.every((id, i) => s.slots[i] === id) && s.slots.slice(want.length).every((v) => v == null);
  return same && s.order === "auto" ? s : openAll(s, want);
}
/** Panels whose camera no longer exists are emptied. */
export const prune = (s: LvState, existing: Set<number>): LvState =>
  s.slots.some((v) => v != null && !existing.has(v)) ? { ...s, slots: s.slots.map((v) => (v != null && existing.has(v) ? v : null)) } : s;

// ---------------------------------------------------------------- remembered per browser (only camera ids and the layout)
const KEY = "cctv.liveview.v1";
export interface Store { getItem(k: string): string | null; setItem(k: string, v: string): void }
export function loadState(store: Store | null): LvState {
  try {
    const raw = store?.getItem(KEY);
    if (!raw) return emptyState();
    const j = JSON.parse(raw) as Partial<LvState>;
    const layout = (LV_LAYOUTS as readonly number[]).includes(j.layout as number) ? (j.layout as LvLayout) : 16;
    const slots = Array.from({ length: SLOTS }, (_, i) => (Array.isArray(j.slots) && Number.isInteger(j.slots[i]) ? (j.slots[i] as number) : null));
    return { layout, slots, page: 0, fit: j.fit === "stretch" || j.fit === "crop" ? j.fit : "original", order: j.order === "manual" ? "manual" : "auto" };
  } catch { return emptyState(); }
}
export function hasSaved(store: Store | null): boolean {
  try { return !!store?.getItem(KEY); } catch { return false; }
}
/** Should the grid be filled with the cameras when Live View opens? Yes on a first visit, and also whenever the remembered grid shows no camera at all
 *  (nothing placed, or every camera it showed is gone): an empty workspace is never the starting point while cameras exist. A grid with at least one
 *  camera in it is the operator's own arrangement and is never changed. */
export function needsFill(store: Store | null): boolean {
  return !hasSaved(store) || loadState(store).slots.every((v) => v == null);
}
export function saveState(store: Store | null, s: LvState): void {
  try { store?.setItem(KEY, JSON.stringify({ layout: s.layout, slots: s.slots, fit: s.fit, order: s.order })); } catch { /* private mode: not remembered */ }
}

// ---------------------------------------------------------------- the device tree
export interface TreeCam { id: number; code: string; name: string; source_type: string; is_live: boolean; source_state: string; district: string | null; branch: { id: number; name: string } }
export type Dot = "online" | "offline" | "empty" | "unknown";
export interface TreeChannel { channel: number; title: string; dot: Dot; camera: TreeCam | null; label: string }
export interface TreeDevice { device: NvrDeviceInfo; channels: TreeChannel[] }
export interface Tree { devices: TreeDevice[]; others: TreeCam[] }

/** A channel's dot: a mapped camera that is delivering pictures is online; otherwise what the recorder (or the last picture test) said. Never
 *  "online" without evidence. */
export function channelDot(ch: DeviceChannel | undefined, cam: TreeCam | null): Dot {
  if (cam?.is_live) return "online";
  if (cam && cam.source_state === "DISCONNECTED") return "offline";
  if (!ch) return "unknown";
  if (ch.state === "empty") return "empty";
  if (ch.state === "offline") return "offline";
  if (ch.picture === "available" && ch.state === "online") return "online";
  if (ch.picture && ch.picture !== "available") return ch.picture === "no_stream" ? "empty" : "offline";
  return ch.state === "online" ? "online" : "unknown";
}

const matches = (q: string, ...parts: (string | null | undefined)[]) => !q || parts.some((p) => (p ?? "").toLowerCase().includes(q));

/** Recorders with ALL their channels (as reported, plus any channel a camera already shows), then every camera not on a registered recorder. */
export function buildTree(devices: NvrDeviceInfo[], cams: TreeCam[], query = ""): Tree {
  const q = query.trim().toLowerCase();
  const byId = new Map(cams.map((c) => [c.id, c]));
  const onDevice = new Set<number>();
  const out: TreeDevice[] = devices.map((d) => {
    const nums = new Set<number>([...d.channels.map((c) => c.channel), ...Object.keys(d.cameras).map(Number)]);
    const channels = [...nums].sort((a, b) => a - b).map((n) => {
      const ch = d.channels.find((c) => c.channel === n);
      const ref = d.cameras[String(n)];
      const camera = ref ? byId.get(ref.id) ?? null : null;
      if (camera) onDevice.add(camera.id);
      const label = camera ? `${camera.code} ${camera.name}` : ch?.title ? `Channel ${n} · ${ch.title}` : `Channel ${n}`;
      return { channel: n, title: ch?.title ?? "", dot: channelDot(ch, camera), camera, label };
    });
    return { device: d, channels: channels.filter((c) => matches(q, c.label, c.title, c.camera?.branch.name, c.camera?.district, d.name, d.host)) };
  });
  const others = cams.filter((c) => !onDevice.has(c.id) && matches(q, c.code, c.name, c.branch.name, c.district)).sort((a, b) => compareCodes(a.code, b.code));
  return { devices: q ? out.filter((t) => t.channels.length || matches(q, t.device.name, t.device.host)) : out, others };
}
export const camDot = (c: TreeCam): Dot => (c.is_live ? "online" : c.source_type === "none" ? "empty" : c.source_state === "DISCONNECTED" ? "offline" : "unknown");

/** The automatic order of the workspace: every camera that has a source, by camera NUMBER (CAM-01, CAM-02, ...), whatever recorder channel it shows (a camera's number and
 *  its channel are separate things). An offline camera keeps its place; a slot with no source at all is not shown. `devices` is not used for the order. */
export function defaultOrder(_devices: NvrDeviceInfo[], cams: TreeCam[]): number[] {
  return [...cams].filter((c) => c.source_type !== "none").sort((a, b) => compareCodes(a.code, b.code)).map((c) => c.id);
}
/** camera id -> its recorder channel, for the "CH n" label. */
export function channelOf(devices: NvrDeviceInfo[]): Map<number, number> {
  const m = new Map<number, number>();
  for (const d of devices) for (const [ch, c] of Object.entries(d.cameras)) if (!m.has(c.id)) m.set(c.id, Number(ch));
  return m;
}
/** Download name of a snapshot or recording: camera code and the time stamp (from timefmt.fileStamp), safe for every file system. */
export function mediaName(code: string, stamp: string, ext: "jpg" | "webm"): string {
  return `${code.replace(/[^A-Za-z0-9-]/g, "_") || "camera"}_${stamp}.${ext}`;
}
