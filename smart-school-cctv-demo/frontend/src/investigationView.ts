// Pure helpers for the Video Investigation page, so they are tested without a browser.

export interface InvConfig {
  max_bytes: number; max_seconds: number; interval: { min: number; max: number; default: number }; storage_problem: string | null; enabled: boolean;
  max_samples?: number; auto_all_up_to_s?: number; interval_help?: string; inbox_label?: string;
  disk?: { free_bytes: number; low: boolean; warning: string | null };
}
export interface Estimate { samples_total: number; samples_done: number; seconds_left: number; basis: string; samples_per_second: number }
export type Scope = "all" | "registered";
export interface StorageInfo { label: string; synced: boolean; service: string | null; notice: string | null; refused: string | null }
export type Lane = "confirmed" | "uncertain" | "unknown";

export const LANES: { lane: Lane; title: string; hint: string }[] = [
  { lane: "confirmed", title: "Confirmed identities", hint: "Registered, eligible people matched in several frames at the approved threshold." },
  { lane: "uncertain", title: "Uncertain detections", hint: "A face was seen but the evidence is not enough to say who it is. No identity is claimed." },
  { lane: "unknown", title: "Unknown faces", hint: "Not a registered person. This is not a security finding by itself." },
];

export function hms(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
}

export function formatBytes(n: number): string {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(n / 1024))} KB`;
}

/** Checks a chosen file before it is uploaded. The server checks again; this only saves a long upload that would be refused. */
export function validateUpload(file: { name: string; size: number } | null, cfg: InvConfig | null): string | null {
  if (!file) return "Choose an MP4 video.";
  if (!/\.mp4$/i.test(file.name)) return "Only MP4 files are accepted.";
  if (file.size <= 0) return "The file is empty.";
  if (cfg && file.size > cfg.max_bytes) return `The video is ${formatBytes(file.size)}; the limit is ${formatBytes(cfg.max_bytes)}.`;
  return null;
}

export function validInterval(v: number, cfg: InvConfig | null): boolean {
  const lo = cfg?.interval.min ?? 0.25, hi = cfg?.interval.max ?? 5;
  return Number.isFinite(v) && v >= lo && v <= hi;
}

/** Position of a finding on the timeline, as percentages of the video length. A very short finding stays visible and clickable. */
export function marker(startS: number, endS: number, durationS: number): { left: number; width: number } {
  const d = Math.max(durationS, 1);
  const width = Math.max(0.8, Math.min(100, ((endS - startS) / d) * 100));
  const left = Math.min(100 - width, Math.max(0, (startS / d) * 100));  // never sticks out past the end of the bar
  return { left, width };
}

const STATUS: Record<string, string> = {
  queued: "Waiting", running: "Analysing", done: "Finished", failed: "Failed", cancelled: "Cancelled", interrupted: "Interrupted",
};
export const statusLabel = (s: string): string => STATUS[s] ?? s;
export const isActive = (s: string): boolean => s === "queued" || s === "running";

export function progressText(job: { status: string; progress: number; duration_s: number }): string {
  if (job.status === "running") return `${Math.round(job.progress * 100)}% (about ${hms(job.progress * job.duration_s)} of ${hms(job.duration_s)})`;
  if (job.status === "done") return `Finished (${hms(job.duration_s)} of video)`;
  return statusLabel(job.status);
}

/** Time left, in words. An estimate from the typical speed is labelled as such until the real speed has been measured. */
export function etaText(e: Estimate | undefined | null): string {
  if (!e || e.samples_total <= 0) return "";
  const left = e.seconds_left <= 0 ? "almost done" : e.seconds_left < 90 ? `about ${e.seconds_left} s left` : `about ${hms(e.seconds_left)} left`;
  return e.basis === "measured" ? left : `${left} (rough guess until the speed is measured)`;
}

/** Long recordings list registered people only unless the person chooses otherwise; short ones list every face. Mirrors the server's default. */
export function defaultScope(durationS: number | null, autoAllUpToS = 7200): Scope {
  return durationS !== null && durationS > autoAllUpToS ? "registered" : "all";
}

/** How many frames a recording needs at an interval, for the "this will be refused / this will take long" hint. */
export const samplesFor = (durationS: number, interval: number): number => Math.ceil(durationS / Math.max(interval, 0.01));

/** What the page may offer for a job, by role and state. The server enforces the same rules. */
export function actionsFor(job: { status: string; hold: boolean; video_available: boolean; can_resume?: boolean }, role: string): string[] {
  const out: string[] = ["open"];
  if (role !== "admin") return out;
  if (isActive(job.status)) out.push("cancel");
  if (job.can_resume) out.push("resume");
  if (["interrupted", "failed", "cancelled", "done"].includes(job.status) && job.video_available) out.push("restart");
  out.push(job.hold ? "release_hold" : "hold");
  if (job.status !== "running" && !job.hold) out.push("delete");
  return out;
}

/** The chosen file, as shown next to the file picker. */
export const fileSummary = (f: { name: string; size: number } | null): string => (f ? `${f.name} - ${formatBytes(f.size)}` : "No file chosen yet");

/** The upload button's label. At 100% the whole file has reached the server, which is now checking it (a separate step). */
export function uploadPhase(pct: number | null): { label: string; busy: boolean } {
  if (pct === null) return { label: "Upload and analyse", busy: false };
  if (pct >= 1) return { label: "Checking the video...", busy: true };
  return { label: `Uploading ${Math.round(pct * 100)}%`, busy: true };
}

/** Why the page could not load its settings, in words a person can act on. A 404 means the server is older than this page. */
export function loadProblem(status: number | undefined, message: string): string {
  if (status === 404) return "The server does not know the Video Investigation feature yet. It is probably still running older code: stop it (Ctrl+C) and start it again, then reload this page.";
  if (status === 401) return "You are signed out. Sign in again.";
  return message || "The Video Investigation settings could not be loaded.";
}

// ---------------------------------------------------------------- the results page: overlay boxes, labels, times
export interface FindingView {
  id: number; lane: Lane; student: { student_code: string; full_name: string } | null; start_s: number; end_s: number;
  boxes: number[][]; frames: number; best_similarity: number | null; identity_hidden?: boolean;
}

/** 00:00:11 style clock for the lists (the player's own bar uses the same style). */
export function hmsFull(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}

export const durationText = (f: { start_s: number; end_s: number }): string => `${Math.max(0, f.end_s - f.start_s).toFixed(1)} s`;

/** Where a clicked finding takes the player, and how long it plays before pausing by itself. */
export const seekTarget = (f: { start_s: number }): number => Math.max(0, f.start_s);
export const stopAfter = (f: { end_s: number }, interval: number): number => f.end_s + Math.max(1, interval * 2);

/** The words on a box and in a list. A name appears ONLY for a confirmed finding; unknown is never anything but "Unknown". */
export function findingTitle(f: Pick<FindingView, "lane" | "student">): string {
  if (f.lane === "confirmed" && f.student) return `${f.student.student_code} ${f.student.full_name}`;
  return f.lane === "unknown" ? "Unknown person" : "Uncertain detection";
}
export function boxLabel(f: Pick<FindingView, "lane" | "student">): string {
  if (f.lane === "confirmed" && f.student) return `${f.student.student_code} (Confirmed)`;
  return f.lane === "unknown" ? "Unknown" : "Uncertain";
}

export interface DrawnBox { id: number; lane: Lane; label: string; left: number; top: number; width: number; height: number }

/** The boxes to draw at video time `t`: for each finding, the stored sample nearest to `t` if it is close enough in time. Real
 *  positions from the analysis only; nothing is drawn between findings or where no face was found. Percentages of the frame. */
const num = (v: unknown, d = 0): number => (typeof v === "number" && Number.isFinite(v) ? v : d);
const str = (v: unknown, d = ""): string => (typeof v === "string" ? v : d);

/** A finding exactly as the page needs it, whatever the server sent. A server that is older than this page leaves out fields
 *  (face boxes, thumbnails); every missing or malformed field gets a safe default instead of crashing the page. */
export function normalizeFinding(raw: unknown): FindingView & Record<string, unknown> {
  const f = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const lane = (["confirmed", "uncertain", "unknown"] as const).includes(f.lane as Lane) ? (f.lane as Lane) : "uncertain";
  const st = f.student && typeof f.student === "object" ? (f.student as Record<string, unknown>) : null;
  const boxes = Array.isArray(f.boxes)
    ? f.boxes.filter((s): s is number[] => Array.isArray(s) && s.length === 5 && s.every((n) => typeof n === "number" && Number.isFinite(n)))
    : [];
  const rev = (f.review && typeof f.review === "object" ? f.review : {}) as Record<string, unknown>;
  const clip = (f.clip && typeof f.clip === "object" ? f.clip : {}) as Record<string, unknown>;
  const ct = f.clock_time && typeof f.clock_time === "object" ? (f.clock_time as Record<string, unknown>) : null;
  return {
    id: num(f.id), lane, student: lane === "confirmed" && st ? { student_code: str(st.student_code), full_name: str(st.full_name) } : null,
    start_s: num(f.start_s), end_s: num(f.end_s, num(f.start_s)), boxes, frames: num(f.frames), usable_frames: num(f.usable_frames),
    best_similarity: typeof f.best_similarity === "number" ? f.best_similarity : null, identity_hidden: f.identity_hidden === true,
    thumb_url: typeof f.thumb_url === "string" && f.thumb_url ? f.thumb_url : null, video_time: str(f.video_time),
    clip: { from: num(clip.from, num(f.start_s)), to: num(clip.to, num(f.end_s)) }, description: str(f.description),
    unverified: f.unverified !== false, label: str(f.label, "Not yet reviewed by a person."),
    review: { status: str(rev.status, "unreviewed"), by: typeof rev.by === "string" ? rev.by : null, at: typeof rev.at === "string" ? rev.at : null, reason: str(rev.reason) },
    clock_time: ct ? { from: str(ct.from), to: str(ct.to), note: str(ct.note) } : null,
    _hasBoxField: Array.isArray(f.boxes), _hasThumbField: "thumb_url" in f,
  };
}

/** The whole results response, made safe to render. `serverOlder` is true when the server omits the newer fields. */
export function normalizeResults(raw: unknown): { job: Record<string, unknown>; findings: ReturnType<typeof normalizeFinding>[]; notice: string; serverOlder: boolean } {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const j = (r.job && typeof r.job === "object" ? r.job : {}) as Record<string, unknown>;
  const findings = (Array.isArray(r.findings) ? r.findings : []).map(normalizeFinding);
  const site = (j.site && typeof j.site === "object" ? j.site : {}) as Record<string, unknown>;
  const counts = j.counts && typeof j.counts === "object" ? (j.counts as Record<string, unknown>) : null;
  const job = {
    ...j, id: num(j.id), status: str(j.status, "queued"), progress: num(j.progress), original_name: str(j.original_name, "video"), size_bytes: num(j.size_bytes),
    site: { id: num(site.id), name: str(site.name, "-") }, purpose: str(j.purpose), interval_s: num(j.interval_s, 0.5), duration_s: num(j.duration_s),
    resolution: /^\d+x\d+$/.test(str(j.resolution)) ? str(j.resolution) : "0x0", created_by: str(j.created_by), created_at: str(j.created_at),
    error: str(j.error), notice: str(j.notice), brief_ignored: num(j.brief_ignored), hold: j.hold === true, video_available: j.video_available === true,
    video_deleted: j.video_deleted === true, codec: str(j.codec).toLowerCase(),
    thumbs: (() => { const th = (j.thumbs && typeof j.thumbs === "object" ? j.thumbs : {}) as Record<string, unknown>;
      return { state: str(th.state), note: str(th.note), progress: num(th.progress) }; })(), counts: counts ? { confirmed: num(counts.confirmed), uncertain: num(counts.uncertain), unknown: num(counts.unknown) } : null,
  };
  return { job, findings, notice: str(r.notice), serverOlder: !("thumbs" in j) || findings.some((f) => !f._hasBoxField || !f._hasThumbField) };
}

export function boxesAt(findings: FindingView[], t: number, interval: number): DrawnBox[] {
  const tol = Math.max(interval * 0.6, 0.3);  // within one sample: a box never shows before the face is first seen or after it is last seen
  const out: DrawnBox[] = [];
  for (const f of findings) {
    let best: number[] | null = null;
    for (const s of Array.isArray(f.boxes) ? f.boxes : []) {
      const d = Math.abs(s[0] - t);
      if (d <= tol && (best === null || d < Math.abs(best[0] - t))) best = s;
    }
    if (best) out.push({ id: f.id, lane: f.lane, label: boxLabel(f), left: best[1] * 100, top: best[2] * 100, width: best[3] * 100, height: best[4] * 100 });
  }
  return out;
}

export const LANE_ORDER: Lane[] = ["confirmed", "uncertain", "unknown"];
export function groupByLane<T extends { lane: Lane; start_s: number }>(items: T[]): Record<Lane, T[]> {
  const g: Record<Lane, T[]> = { confirmed: [], uncertain: [], unknown: [] };
  for (const f of [...items].sort((a, b) => a.start_s - b.start_s)) g[f.lane].push(f);
  return g;
}

/** True when a finished analysis has findings but none of them has a thumbnail or box: it was made before those existed. */
export const needsReanalysis = (items: { thumb_url?: string | null; boxes?: number[][]; identity_hidden?: boolean }[]): boolean =>
  items.length > 0 && items.every((f) => !f.thumb_url && (f.boxes?.length ?? 0) === 0 && !f.identity_hidden);

// ---------------------------------------------------------------- playing the video in the browser
const PLAYS = new Set(["h264", "avc1", "avc3", "vp80", "vp8", "vp90", "vp09", "av01", "av1"]);
const HEVC = new Set(["hevc", "hev1", "hvc1", "h265", "x265"]);

/** The video's format in words. The analysis reads any format OpenCV can decode; a browser plays far fewer. */
export function codecLabel(codec: string): string {
  const c = (codec || "").toLowerCase();
  if (!c) return "unknown";
  if (c === "h264" || c === "avc1" || c === "avc3") return "H.264";
  if (HEVC.has(c)) return "H.265 (HEVC)";
  if (c === "mp4v" || c === "fmp4" || c === "xvid" || c === "divx") return "MPEG-4 Part 2";
  return c.toUpperCase();
}

/** What to tell the person about playback, or null when nothing needs saying. `failed` = the browser reported it cannot play it. */
export function playbackNote(codec: string, failed: boolean): string | null {
  const c = (codec || "").toLowerCase();
  const known = c !== "";
  if (known && PLAYS.has(c)) return failed ? "This video is H.264-style and normally plays, but the browser could not start it. The file may be damaged, still syncing, or blocked by the browser. The findings are still valid." : null;
  if (known && HEVC.has(c)) return "This video uses H.265 (HEVC), which many browsers cannot play (phones record it by default). The analysis worked and the findings are valid. To watch it here, convert it to H.264 MP4; or open the original file in a video player.";
  if (known) return `This video uses the ${codecLabel(c)} format, which browsers cannot play. The analysis worked and the findings are valid. Convert it to H.264 MP4 to watch it here, or open the original file in a video player.`;
  return failed ? "This browser cannot play this video's format (browsers need H.264). The findings are still valid; open the original file in a video player to watch it." : null;
}

export const thumbsActive = (state: string): boolean => state === "queued" || state === "running";
