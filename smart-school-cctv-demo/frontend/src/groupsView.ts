// Camera groups and officers (Phase 1A): pure helpers for the two pages, so the rules can be tested without a browser.
export interface GroupCamera { id: number; code: string; name: string; source_type: string; status: string }
export interface GroupOfficer { officer_id: number; full_name: string; designation: string; officer_active: boolean; receive_fault: boolean; receive_investigation: boolean; view_evidence: boolean }
export interface CameraGroup { id: number; name: string; description: string; active: boolean; cameras: GroupCamera[]; officers: GroupOfficer[]; updated_at: string | null; created_at: string | null }
export interface OfficerAssignment { group_id: number; group_name: string; group_active: boolean; receive_fault: boolean; receive_investigation: boolean; view_evidence: boolean }
export interface OfficerRec { id: number; full_name: string; designation: string; mobile: string; active: boolean; is_senior?: boolean; is_it_team?: boolean; sms_consent?: boolean; sms_consent_at?: string | null; user: { id: number; email: string } | null; assignments: OfficerAssignment[] }
export interface OfficerHistory { ts: string; actor: string; action: string; detail: string }
/** One audit entry about a camera group (same shape as an officer's history). */
export type GroupHistory = OfficerHistory;

/** International format, like the server checks it: + then 7 to 15 digits, not starting with 0. */
export const validMobile = (s: string) => /^\+[1-9]\d{6,14}$/.test(s.trim());

/** Investigation notifications and evidence access stay switched off until legal approval; only the camera-fault permission can be set now. */
export const LEGAL_LOCK_NOTE = "Disabled until legal approval.";

/** The organisation-level roles of an officer, in words (Phase 2a: who is told about recorder outages and escalations). */
export const roleLabels = (o: { is_senior?: boolean; is_it_team?: boolean }) => [o.is_senior && "Senior Officer", o.is_it_team && "IT Team"].filter(Boolean) as string[];

/** What an officer is told about in one group, in words. */
export function permissionSummary(a: { receive_fault: boolean; receive_investigation: boolean; view_evidence: boolean }): string {
  const p = [a.receive_fault && "camera faults", a.receive_investigation && "investigations", a.view_evidence && "evidence"].filter(Boolean) as string[];
  return p.length ? p.join(", ") : "no notifications";
}

/** Cameras with no group, shown first when choosing what to assign; the rest are listed with their current group so a move is a visible, deliberate choice. */
export function needsMove(cameraId: number, groups: CameraGroup[], targetGroupId: number): CameraGroup | undefined {
  return groups.find((g) => g.id !== targetGroupId && g.cameras.some((c) => c.id === cameraId));
}

/** Officers who would actually be told about camera faults in this group right now. */
export const activeFaultRecipients = (g: CameraGroup) => g.officers.filter((o) => o.officer_active && o.receive_fault && g.active);
