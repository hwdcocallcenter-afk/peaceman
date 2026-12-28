// Incident SMS outbox (Phase 2a, dry run): pure helpers for the panel on the Notification Settings page.
export interface OutboxRow {
  id: number; incident_id: number | null; recipient: string; role: string; kind: string; status: string; reason: string; attempts: number; segments: number; body: string;
  provider: string; created_at: string | null; updated_at: string | null; sent_at: string | null; hold_until: string | null; next_attempt_at: string | null; real_message_sent: boolean;
  provider_status?: string; provider_error_code?: string; billed_segments?: number; status_checks?: number; delivered_at?: string | null;
}
export interface OutboxStatus {
  mode: string; requested_mode?: string; problems?: string[]; paused?: boolean; test_number?: string; breaker_open?: boolean; can_send_real?: boolean;
  consent?: { granted: number; active_officers: number };
  enabled: boolean; provider: string; sends_real_messages: boolean; by_status: Record<string, number>; total: number; last_hour: number; last_day: number;
  limits: { per_recipient_hour: number; per_hour: number; per_day: number }; rules: { hold_max_s: number; escalate_after_s: number; max_attempts: number };
}
export interface Sample { label: string; body: string; segments: number; characters: number }

/** [label, Badge kind] per status. "Dry run" is a message that WOULD have been sent: nothing leaves this computer in this version. */
export const STATUS: Record<string, [string, string]> = {
  queued: ["Queued", "pending"], held: ["Held", "pending"], suppressed: ["Not needed", "muted"], sending: ["Sending", "pending"], dry_run: ["Dry run", "demo"], sent: ["Sent", "online"],
  delivered: ["Delivered", "online"], failed: ["Failed", "offline"], cancelled: ["Cancelled", "muted"], rate_limited: ["Dropped (limit)", "muted"], unconfirmed: ["Unconfirmed", "offline"],
  undelivered: ["Not delivered", "offline"], no_receipt: ["No delivery report", "pending"],
};
export const KIND: Record<string, string> = { down: "Fault", recovery: "Recovery", escalation: "Escalation" };
export const ROLE: Record<string, string> = { group: "Camera group", it: "IT Team", senior: "Senior Officer" };

export const statusLabel = (s: string) => STATUS[s]?.[0] ?? s;

/** The one honest paragraph the panel always shows: what is requested, what is really in effect, and whether anything can leave this computer. */
export function modeNote(st: OutboxStatus | null): string {
  if (!st) return "";
  if (!st.enabled) return st.requested_mode && st.requested_mode !== "off" ? `Incident SMS: "${st.requested_mode}" is not a valid mode, so it is off. No message is planned.` : "Incident SMS is off (INCIDENT_SMS_MODE=off). No message is planned.";
  if (st.requested_mode && st.requested_mode !== st.mode) {
    return `${st.requested_mode} was requested but is NOT in effect${st.problems?.length ? ` (${st.problems.join("; ")})` : ""}. Running as ${st.mode.replace("_", " ")}: NOTHING is sent.`;
  }
  if (st.mode === "dry_run") return "Dry run: messages are planned and recorded here exactly as they would be sent, but NOTHING is sent. No SMS provider is connected.";
  const where = st.mode === "live_test" ? `Test mode: real sending only to the one approved number ${st.test_number ?? ""}, marked [TEST].` : "Live mode.";
  return `${where} ${st.paused ? "Sending is PAUSED: nothing leaves until an administrator resumes it." : "Sending is ACTIVE."}${st.breaker_open ? " It was paused automatically after repeated provider failures." : ""}`;
}

/** The switch line: paused is the safe default and the state after every restart until an administrator resumes. */
export const switchLabel = (paused: boolean | undefined) => (paused === false ? "Sending is active" : "Sending is paused");

/** "3 held, 2 dry run": the non-empty statuses in a fixed order. */
export function summary(by: Record<string, number>): string {
  const order = Object.keys(STATUS);
  return order.filter((k) => (by[k] ?? 0) > 0).map((k) => `${by[k]} ${statusLabel(k).toLowerCase()}`).join(", ");
}

/** What is waiting on a limit, in words (the server's reason text is kept for the details). */
export const isWaiting = (r: OutboxRow) => r.status === "queued" || r.status === "held";
