import type { AlertMessage, EvidenceInfo, MatchStatus } from "./alertText";
export interface Branch { id: number; name: string; city: string; active: boolean }
export interface Rule {
  id: number; student_id: number; name: string; kind: "cross_site" | "watch_site"; branch_id: number | null;
  camera_id: number | null; exempt_branch_ids: number[]; priority: "normal" | "high"; enabled: boolean;
  starts_at: string | null; expires_at: string | null;
}
export interface Student {
  id: number; student_code: string; full_name: string; status: string; templates: number;
  registration: string; branch: { id: number; name: string };
  monitoring_reason: string; authorization_ref: string; review_status: "pending" | "approved" | "rejected";
  valid_from: string | null; expires_at: string | null; applicable_branch_ids: number[];
  monitoring: string; photo_ids: number[]; rules: Rule[];
  registered_district: string | null; created_at: string | null;  // created_at = the one registration date, set by the server
  consent_status: "unrecorded" | "granted" | "withdrawn"; consent_recorded_at: string | null; consent_recorded_by: string | null;
}
export interface EventRec {
  id: number; ts: string; outcome: "normal" | "cross_branch" | "rule_match" | "unrecognized" | "technical";
  similarity: number | null; input_source: string; detail: string;
  rule_name: string | null; priority: "normal" | "high"; has_evidence: boolean; severity?: "high" | "medium" | "low";
  camera: { id: number; code: string; name: string; district: string | null; district_verified?: boolean };
  observed_branch: { id: number; name: string };
  student: { id: number; student_code: string; full_name: string; registered_district: string | null; registered_at: string | null } | null;
  registered_branch: { id: number; name: string } | null;
  alert?: { id: number; status: string; kind: string } | null;
  message: AlertMessage; match_status: MatchStatus; evidence_info: EvidenceInfo;
}
export interface CameraHealth {
  id: number; code: string; name: string; branch: string; source_type: Camera["source_type"]; monitor_running: boolean;
  district?: string | null;
  health_state: "healthy" | "no_recent_frames" | "reconnecting" | "offline" | "demo" | "not_monitored" | "unconfigured"; metrics: boolean; note?: string;
  connected?: boolean; last_frame_at?: string | null; last_frame_age_seconds?: number | null;
  last_connected_at?: string | null; last_disconnected_at?: string | null;
  reconnect?: { state: string; attempts_since_loss: number; retry_every_seconds: number | null; successful_reconnects: number; total_failures: number };
  uptime?: { window_hours: number; observed_seconds: number; percent: number | null };
  last_error?: string | null; last_error_at?: string | null;
  last_technical_alert?: { event_id: number; ts: string; detail: string } | null;
  pipeline?: Pipeline;
}
export interface Summ { n: number; median: number; p95: number; max: number }
export interface Perf {
  resolution: string | null; incoming_fps: number; last_frame_age_ms: number | null;
  frame_gaps: { longest_s: number; stalls: number; stall_over_s: number; window_s: number } | null;
  read_ms: Summ | null; read_cpu_ms: Summ | null; stream_lag_drift_s: number | null;
  preview: { build_ms: Summ | null; jpeg_kb: Summ | null; pictures_per_s: number; newest_age_ms: number | null };
  recognition: { submitted: number; processed: number; replaced_by_newer: number; queue_wait_ms: Summ | null; analysis_ms: Summ | null; frame_to_result_ms: Summ | null };
  thread_cpu_pct: { reader: number; recognition: number };
}
export interface RetryState { stage: string | null; message: string | null; parked: boolean; attempts: number; next_retry_in_s: number | null }
export interface Pipeline { worker: string; restarts: number; retry?: RetryState; server_cpu_pct?: number; frames_read?: number; perf?: Perf }
export interface Sighting {
  message: AlertMessage; match_status: MatchStatus; evidence_info: EvidenceInfo;
  event_id: number; ts: string; person: { id: number; student_code: string; full_name: string; registered_district?: string | null } | null;
  camera: { id: number; code: string; name: string; district: string | null };
  site: { id: number; name: string }; registered_site: { id: number; name: string } | null; outcome: string; rule_name: string | null;
  similarity: number | null; verification: "provisional" | "confirmed" | "rejected"; verified_by: string | null; verified_at: string | null;
  alert: { id: number; status: string } | null; evidence: { available: boolean; url: string | null };
}
export interface PersonHistory {
  items: Sighting[]; count: number; restricted: string | null; timezone: string; notice: string;
  sources: { stored_live_events: boolean; recorded_video_search: boolean; note: string };
}
export const cameraLabel = (c: { code: string; name?: string; district?: string | null }) => `${c.code}${c.name ? " " + c.name : ""}${c.district ? ` - ${c.district}` : ""}`;
export interface LocalDevice { index: number; available: boolean | null; in_use_by?: string; width?: number; height?: number; detail: string }
export interface AuditRec { id: number; ts: string; actor: string; role: string; action: string; status_code: number | null; detail: string }
export interface Camera {
  id: number; code: string; name: string; source_type: "simulated" | "video_file" | "ip" | "local_device" | "webcam" | "none";
  source_state: "LIVE" | "VIDEO DEMO" | "DISCONNECTED" | "UNCONFIGURED"; source_message: string;
  last_frame_at: string | null; last_connected_at: string | null; last_error: string | null; last_error_at: string | null;
  reconnect_attempts: number; reconnecting: boolean;
  district: string | null; district_verified?: boolean; district_verified_by?: string | null; district_verified_at?: string | null; status: "online" | "offline" | "demo"; display_status: "LIVE" | "OFFLINE" | "VIDEO DEMO"; label: string; is_live: boolean; source_host: string | null; monitoring: boolean; branch: { id: number; name: string }; last_event: EventRec | null;
}
export interface AlertRec {
  id: number; kind: string; status: string; reviewer: string | null; notes: string;
  reviewed_at: string | null; created_at: string; event: EventRec;
}
export interface Dashboard {
  camera_states?: Record<string, number>;
  students_enrolled: number; students_with_templates: number; active_branches: number;
  camera_status: Record<string, number>; cameras: number; events_today: number;
  pending_cross_branch: number; pending_alerts: number; outcome_counts: Record<string, number>; recent: EventRec[];
}
export interface AppConfig {
  similarity_threshold: number; cooldown_seconds: number; retention_days: number;
  ai_configured: boolean; face_engine_available: boolean; face_engine_error: string;
  timezone: string; display_language: string; process_fps: number; evidence_enabled: boolean; liveness_detection: boolean; encryption_at_rest: boolean;
  max_upload_mb?: number; max_image_megapixels?: number;
}
export interface LiveMsg {
  type: "event" | "alert_update" | "camera"; event?: EventRec; alert_id?: number | null; status?: string; code?: string; id?: number;
}
/** One face being followed across live frames. student_code is present ONLY when the person was confirmed. */
export interface TrackView {
  track: number; status: "recognizing" | "unknown" | "matched"; box: number[]; usable: boolean; quality: string | null;
  frames_matched: number; frames_needed: number; student_code: string | null; outcome: string | null;
}
export interface RecognizeResult {
  outcome: "normal" | "cross_branch" | "rule_match" | "unrecognized" | "technical" | "rejected" | "pending";
  pending?: boolean; tracking?: { frames_matched: number; frames_needed: number; certain: boolean };
  tracks?: TrackView[];
  stage?: "no_face" | "face_rejected"; frame?: { width: number; height: number; brightness: number; contrast: number; weak_candidates: number; best_candidate_score: number | null;
    channels?: number; mean_bgr?: number[]; found_when_rotated?: Record<string, number> | null;
    browser?: { width: number; height: number; brightness: number | null }; matches_browser?: boolean } | null;
  reason?: string; message?: string; deduplicated?: boolean; event?: EventRec; threshold?: number;
  faces?: { outcome: string; student_code: string | null; similarity: number | null }[]; faces_detected?: number;
  diagnostics?: { enrolled_templates: number; eligible_templates: number; skipped_records: Record<string, number>; best_similarity: number | null; threshold: number };
}
export interface AiResult { text: string; source: "anthropic" | "fallback"; note: string }

let onUnauthorized: () => void = () => {};
export const setUnauthorizedHandler = (fn: () => void) => { onUnauthorized = fn; };

export class ApiError extends Error {
  constructor(public status: number, message: string, public body?: unknown) { super(message); }
}

export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...rest } = init;
  const headers = new Headers(rest.headers);
  if (json !== undefined) { headers.set("Content-Type", "application/json"); rest.body = JSON.stringify(json); }
  const method = (rest.method ?? "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {  // CSRF: echo the token the server put in the readable "csrf" cookie
    const m = document.cookie.match(/(?:^|;\s*)csrf=([^;]+)/);
    if (m) headers.set("X-CSRF-Token", decodeURIComponent(m[1]));
  }
  const res = await fetch(`/api${path}`, { ...rest, headers, credentials: "same-origin" });
  if (res.status === 401 && !path.startsWith("/auth/login")) onUnauthorized();
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const d = body?.detail;
    const msg = typeof d === "string" ? d : d?.message ?? (Array.isArray(d) ? "Invalid input." : `Request failed (${res.status})`);
    throw new ApiError(res.status, msg, d);
  }
  return body as T;
}

/** Tell the server a browser webcam stopped, even while the page is closing (a keepalive request survives the page unloading). */
export function sendWebcamOffline(cameraId: number): void {
  const m = document.cookie.match(/(?:^|;\s*)csrf=([^;]+)/);
  try {
    fetch(`/api/cameras/${cameraId}`, { method: "PUT", keepalive: true, credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(m ? { "X-CSRF-Token": decodeURIComponent(m[1]) } : {}) }, body: JSON.stringify({ status: "offline" }) }).catch(() => {});
  } catch { /* the page is going away: the server notices missing frames within 20 seconds anyway */ }
}

/** Upload a large video with a progress callback (fetch cannot report upload progress). Same CSRF and error rules as api(). */
export function uploadWithProgress<T>(path: string, form: FormData, onProgress: (fraction: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", `/api${path}`);
    x.withCredentials = true;
    const m = document.cookie.match(/(?:^|;\s*)csrf=([^;]+)/);
    if (m) x.setRequestHeader("X-CSRF-Token", decodeURIComponent(m[1]));
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.onerror = () => reject(new ApiError(0, "The upload could not reach the server."));
    x.onload = () => {
      let body: { detail?: unknown } | null = null;
      try { body = JSON.parse(x.responseText); } catch { body = null; }
      if (x.status >= 200 && x.status < 300) return resolve(body as T);
      const d = body?.detail;
      reject(new ApiError(x.status, typeof d === "string" ? d : Array.isArray(d) ? "Invalid input." : `Upload failed (${x.status})`, d));
    };
    x.send(form);
  });
}

export function imageForm(blob: Blob, fields: Record<string, string> = {}): FormData {
  const f = new FormData();
  Object.entries(fields).forEach(([k, v]) => f.append(k, v));
  f.append("image", blob, "frame.jpg");
  return f;
}

export const qs = (p: Record<string, string | number | undefined>) => {
  const s = Object.entries(p).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`);
  return s.length ? `?${s.join("&")}` : "";
};

export { fmtDate, fmtTime, fullTime, getDisplayTimezone, setDisplayTimezone, todayInZone, zoneParts } from "./timefmt";
export const OUTCOME_LABEL: Record<string, string> = {
  normal: "Registered person recognised", cross_branch: "Cross-site warning", rule_match: "Rule triggered", unrecognized: "Unidentified face (no match)", technical: "Technical",
};














export interface SnapshotPage {
  items: (EventRec & { event_id: number })[]; total: number; page: number; page_size: number; pages: number;
  availability: "saved" | "missing" | "all"; timezone: string; notice: string;
}

