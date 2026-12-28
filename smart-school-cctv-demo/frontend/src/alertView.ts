// How an alert presents WHO was matched versus WHERE the camera is. Pure, so the rules can be tested without a browser.
// A match is a candidate until a person confirms it; cross-site matches stay pending review like any other.
export interface AlertLike {
  kind: string; status: string; reviewer: string | null; reviewed_at: string | null;
  event: {
    ts: string; similarity: number | null; rule_name: string | null;
    student: { full_name: string; student_code: string; registered_district?: string | null; registered_at?: string | null } | null;
    registered_branch: { name: string } | null; observed_branch: { name: string };
    camera: { code: string; name: string; district: string | null };
  };
}

export type MatchStatus = "provisional" | "confirmed" | "rejected" | "none";

export function describeAlert(a: AlertLike, fmt: (iso: string) => string) {
  const e = a.event;
  const person = e.student;
  const crossSite = !!(person && e.registered_branch && e.registered_branch.name !== e.observed_branch.name);
  const status: MatchStatus = !person ? "none" : a.status === "confirmed" ? "confirmed"
    : a.status === "dismissed" || a.status === "false_positive" ? "rejected" : "provisional";
  const labels: Record<MatchStatus, string> = {
    none: "No registered person was identified.",
    provisional: crossSite
      ? "Provisional cross-site match: pending human review. This is not a confirmed identity."
      : "Provisional match: pending human review. This is not a confirmed identity.",
    confirmed: `Confirmed by ${a.reviewer ?? "an authorised reviewer"}${a.reviewed_at ? ` at ${fmt(a.reviewed_at)}` : ""}.`,
    rejected: `Rejected by ${a.reviewer ?? "a reviewer"}: not treated as this person.`,
  };
  return {
    registered: person ? {
      name: person.full_name, id: person.student_code, site: e.registered_branch?.name ?? "not recorded",
      district: person.registered_district ?? "not recorded", registeredAt: person.registered_at ?? null,
    } : null,
    observed: {
      camera: `${e.camera.code} ${e.camera.name}`, district: e.camera.district ?? "not set", site: e.observed_branch.name,
      time: fmt(e.ts),
    },
    crossSite, status, label: labels[status], pendingReview: status === "provisional",
    score: person && e.similarity != null ? e.similarity.toFixed(3) : null, rule: e.rule_name,
  };
}

