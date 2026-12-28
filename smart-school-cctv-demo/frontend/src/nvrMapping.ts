// Pure helpers for the NVR channel discovery dialog, so they are tested without a browser. Nothing here holds a password.
import type { Connection, LastKnown } from "./recorderStatus.ts";
export const NVR_CHANNELS = [1, 2, 3, 4, 5, 6, 7, 8];

export type ChannelStatus = "available" | "login_refused" | "forbidden" | "no_stream" | "no_picture" | "no_video" | "unreachable" | "not_tested" | "no_answer" | "empty" | "offline" | "error";
export interface ChannelResult {
  channel: number; status: ChannelStatus; ok: boolean; message: string; path?: string;
  preview?: string; fingerprint?: string; width?: number; height?: number; blocked?: boolean;
}
export interface MapCamera { id: number; code: string; name: string; source_type: string; branch?: { id: number } }
/** target: "" = not mapped, "new" = a new camera, otherwise the id of an existing camera. */
export interface MapRow { channel: number; target: "" | "new" | number; code: string; name: string; branchId: number | null; district?: string }

export const STATUS_TEXT: Record<ChannelStatus, string> = {
  available: "Live picture received", login_refused: "Login refused", forbidden: "This account may not view this channel",
  no_stream: "No stream on this channel", no_picture: "No picture (no camera connected or no signal)", no_video: "No video track",
  unreachable: "Recorder not reachable", no_answer: "Recorder did not answer", empty: "Empty: no camera connected", offline: "Camera offline", not_tested: "Not tested", error: "Test failed",
};

/** Cameras a channel may be mapped to: unconnected ones and network cameras. The browser webcam, USB and demo sources are left alone. */
export const mappingTargets = (cams: MapCamera[]): MapCamera[] => cams.filter((c) => c.source_type === "none" || c.source_type === "ip");

export const emptyRows = (channels: number[] = NVR_CHANNELS): MapRow[] => channels.map((channel) => ({ channel, target: "", code: "", name: "", branchId: null }));

/** Which camera ID each recorder channel becomes with Auto-assign. CAM-05 is skipped: it stays the browser webcam. */
export const AUTO_CODES: Record<number, string> = { 1: "CAM-01", 2: "CAM-02", 3: "CAM-03", 4: "CAM-04", 5: "CAM-06", 6: "CAM-07", 7: "CAM-08", 8: "CAM-09" };

/** The site a new camera gets unless the administrator picks another: the site most of this recorder's cameras (else most of all network cameras, else of any
 *  camera) already belong to. It is only a pre-selection: the dropdown stays, and Apply no longer waits for a click on it. null when no camera exists yet. */
export function defaultBranchId(cams: MapCamera[], assigned?: Record<number, number>): number | null {
  const on = assigned ? new Set(Object.values(assigned)) : null;
  const pools = [on ? cams.filter((c) => on.has(c.id)) : [], cams.filter((c) => c.source_type === "ip"), cams];
  for (const pool of pools) {
    const count = new Map<number, number>();
    for (const c of pool) if (c.branch) count.set(c.branch.id, (count.get(c.branch.id) ?? 0) + 1);
    if (count.size) return [...count.entries()].sort((a, b) => b[1] - a[1] || a[0] - b[0])[0][0];
  }
  return null;
}

/** Fill in the mapping for review: each WORKING channel goes to its camera ID (an existing camera if there is one, otherwise a new camera).
 *  A channel without a picture stays unmapped, an existing camera that is not a network camera (webcam, USB, demo) is left alone, and a new
 *  camera's site is left for the administrator to choose (never guessed). Nothing is saved: Apply is still needed. */
export function autoAssign(results: ChannelResult[], cams: MapCamera[], channels: number[] = NVR_CHANNELS, assigned?: Record<number, number>, branchId: number | null = null): MapRow[] {
  if (assigned) return keepAndFill(results, cams, channels, assigned, branchId);
  const targets = mappingTargets(cams);
  return channels.map((channel) => {
    const code = AUTO_CODES[channel];
    const r = results.find((x) => x.channel === channel);
    const none: MapRow = { channel, target: "", code: "", name: "", branchId: null };
    if (!code || r?.status !== "available") return none;
    const existing = cams.find((c) => c.code === code);
    if (existing) return targets.includes(existing) ? { ...none, target: existing.id } : none;
    return { ...none, target: "new", code, name: `NVR channel ${channel}`, branchId };
  });
}

/** Auto-assign for a registered recorder, which knows which camera already shows each channel (`assigned`: channel -> camera id).
 *  A channel that already has a camera KEEPS it (never overwritten). Each other working channel gets the next camera that has no source yet,
 *  then a new camera with the lowest free ID (CAM-05, the webcam, is never touched). Sites are left for the administrator. */
function keepAndFill(results: ChannelResult[], cams: MapCamera[], channels: number[], assigned: Record<number, number>, branchId: number | null): MapRow[] {
  const taken = new Set(Object.values(assigned));
  const spare = cams.filter((c) => c.source_type === "none" && !taken.has(c.id)).sort((a, b) => a.code.localeCompare(b.code));
  const codes = new Set(cams.map((c) => c.code));
  let n = 0;
  const nextCode = () => { do n += 1; while (codes.has(`CAM-${String(n).padStart(2, "0")}`)); const c = `CAM-${String(n).padStart(2, "0")}`; codes.add(c); return c; };
  return channels.map((channel) => {
    const none: MapRow = { channel, target: "", code: "", name: "", branchId: null };
    if (results.find((x) => x.channel === channel)?.status !== "available") return none;
    if (assigned[channel] != null) return { ...none, target: assigned[channel] };
    const free = spare.shift();
    if (free) return { ...none, target: free.id };
    return { ...none, target: "new", code: nextCode(), name: `NVR channel ${channel}`, branchId };
  });
}

/** Stop the sequence only after a refused login (further attempts could lock the account) or when the recorder itself cannot be reached.
 *  A channel that does not answer, has no stream or no picture says nothing about the other channels, so they are still tested. */
export const stopAfter = (r: ChannelResult): boolean => r.status === "login_refused" || !!r.blocked || r.status === "unreachable";
/** A short pause between channels lets the recorder close the previous test's stream before the next one is opened. */
export const CHANNEL_GAP_MS = 1500;

/** Working channels that sent exactly the same picture (the recorder may have the same camera on two channels). */
export function samePicture(results: ChannelResult[]): Map<number, number[]> {
  const out = new Map<number, number[]>();
  for (const a of results) {
    if (!a.ok || !a.fingerprint) continue;
    const twins = results.filter((b) => b !== a && b.ok && b.fingerprint === a.fingerprint).map((b) => b.channel);
    if (twins.length) out.set(a.channel, twins);
  }
  return out;
}

const CODE_RE = /^[A-Z0-9][A-Z0-9-]{1,15}$/;

/** Everything that stops Apply, in words. An empty list means the mapping may be sent for the server's own checks. */
export function mappingProblems(rows: MapRow[], results: ChannelResult[], cams: MapCamera[]): string[] {
  const out: string[] = [];
  const used = rows.filter((r) => r.target !== "");
  if (!used.length) out.push("Choose a camera for at least one channel.");
  const byChannel = new Map(results.map((r) => [r.channel, r]));
  const seen = new Map<string, number>();
  for (const r of used) {
    if (byChannel.get(r.channel)?.status !== "available") out.push(`Channel ${r.channel} has no working picture, so it cannot be mapped.`);
    if (r.target === "new") {
      const code = r.code.trim().toUpperCase();
      if (!CODE_RE.test(code)) out.push(`Channel ${r.channel}: the new camera ID must be 2-16 letters, digits or hyphens, such as CAM-06.`);
      else if (cams.some((c) => c.code === code)) out.push(`Channel ${r.channel}: ${code} already exists. Choose it from the list instead.`);
      if (!r.name.trim()) out.push(`Channel ${r.channel}: give the new camera a name.`);
      if (r.branchId == null) out.push(`Channel ${r.channel}: choose the site of the new camera.`);
      const key = "new:" + code;
      if (seen.has(key)) out.push(`${code} is used for channels ${seen.get(key)} and ${r.channel}.`);
      seen.set(key, r.channel);
    } else {
      const key = "cam:" + r.target;
      const cam = cams.find((c) => c.id === r.target);
      if (seen.has(key)) out.push(`${cam?.code ?? "A camera"} is chosen for channels ${seen.get(key)} and ${r.channel}. Each camera shows one channel.`);
      seen.set(key, r.channel);
    }
  }
  return out;
}

export function applyMappings(rows: MapRow[]) {
  return rows.filter((r) => r.target !== "").map((r) => r.target === "new"
    ? { channel: r.channel, new_camera: { code: r.code.trim().toUpperCase(), name: r.name.trim(), branch_id: r.branchId, ...(r.district?.trim() ? { district: r.district.trim() } : {}) } }
    : { channel: r.channel, camera_id: r.target });
}

/** The confirmation text: exactly what will change. */
export function summary(rows: MapRow[], cams: MapCamera[]): string {
  return rows.filter((r) => r.target !== "").map((r) => r.target === "new"
    ? `Channel ${r.channel} -> new camera ${r.code.trim().toUpperCase()} ${r.name.trim()}`
    : `Channel ${r.channel} -> ${cams.find((c) => c.id === r.target)?.code ?? "?"} (its current source is replaced)`).join("\n");
}

/** A registered recorder as the server describes it (never with its password). */
export interface DeviceChannel { channel: number; title: string; state: "online" | "offline" | "empty" | "unknown"; picture?: ChannelStatus; camera?: { id: number; code: string; name: string } | null }
export interface NvrDeviceInfo {
  id: number; name: string; vendor: string; host: string; port: number; http_port: number; username: string; has_password: boolean; enabled: boolean;
  status: "unknown" | "online" | "login_refused" | "unreachable" | "error" | "disabled"; status_message: string; channel_count: number | null;
  channels: DeviceChannel[]; last_checked_at: string | null; cameras: Record<string, { id: number; code: string; name: string }>;
  connection?: Connection; last_known?: LastKnown;  // live status (server recorder_monitor); status above is derived from it
}
export interface DiscoverResult { ok: boolean; stage: string; message: string; blocked?: boolean; device: NvrDeviceInfo }

/** What the recorder itself said about a channel, as a result shown before (or instead of) a picture test. Online and unknown channels are tested. */
export function reportedResult(ch: DeviceChannel): ChannelResult | null {
  if (ch.state === "empty") return { channel: ch.channel, status: "empty", ok: false, message: "The recorder reports no camera on this channel, so it was not tested." };
  if (ch.state === "offline") return { channel: ch.channel, status: "offline", ok: false, message: "The recorder reports that the camera on this channel is disconnected, so it was not tested." };
  return null;
}

/** channel -> camera id of the cameras that already show this recorder's channels. */
export const assignedOf = (d: NvrDeviceInfo): Record<number, number> => Object.fromEntries(Object.entries(d.cameras).map(([ch, c]) => [Number(ch), c.id]));
