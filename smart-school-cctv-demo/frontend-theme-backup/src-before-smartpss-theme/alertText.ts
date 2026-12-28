// Wording helpers for Somali-first alerts. The sentences themselves are built by the server from the stored event;
// nothing here knows any person's or place's name. Pure functions, tested without a browser.
export type Lang = "so" | "en";
export type Bi = { so: string; en: string };

export interface AlertText { headline: string; status?: string; location: string; time: string; registered?: string; cross_site?: string }
export interface AlertMessage { so: AlertText; en: AlertText; state: string; time_local: string; timezone: string }
export interface MatchStatus extends Bi { code: "pending" | "confirmed" | "rejected" | "none" }
export interface EvidenceInfo {
  available: boolean; expected: boolean; captured_at: string | null; source: "live" | "demo" | "manual" | null;
  camera_id: number; camera_code: string; camera_name: string; camera_district: string | null;
  label: Bi | null; reason_code: string | null; reason: Bi | null;
}

export const pickText = (m: AlertMessage, lang: Lang): AlertText => m[lang];
export const statusWord = (s: MatchStatus, lang: Lang): string => s[lang];

/** What to print under a snapshot (or in its place): a clear label, and for a missing one "Sawir lama helin" with the reason. */
export function evidenceCaption(info: EvidenceInfo, lang: Lang, fmt: (iso: string) => string): { kind: "live" | "demo" | "manual" | "missing" | "none"; text: string; detail: string } {
  if (info.available && info.source) {
    return { kind: info.source, text: info.label ? info.label[lang] : "", detail: info.captured_at ? fmt(info.captured_at) : "" };
  }
  if (!info.expected) return { kind: "none", text: "", detail: "" };
  return { kind: "missing", text: info.label ? info.label[lang] : "Sawir lama helin", detail: info.reason ? info.reason[lang] : "" };
}

export const UI: Record<string, Bi> = {
  registered: { so: "Qofka diiwaangashan", en: "Registered person" },
  seen: { so: "Meesha laga arkay", en: "Where it was seen" },
  name: { so: "Magaca buuxa", en: "Full name" },
  id: { so: "Lambarka diiwaanka", en: "Registry ID" },
  camera: { so: "Kaamirada", en: "Camera" },
  district: { so: "Degmada kaamirada", en: "Camera district" },
  site: { so: "Goobta", en: "Site" },
  time: { so: "Waqtiga", en: "Time" },
  score: { so: "Dhibcaha isbarbardhigga", en: "Match score" },
  status: { so: "Xaaladda aqoonsiga", en: "Match status" },
  snapshot: { so: "Sawirka dhacdada (laga qaaday kaamirada)", en: "Event snapshot (from the camera)" },
  latest: { so: "Dhacdooyinkii u dambeeyey", en: "Latest events" },
  none: { so: "Weli dhacdo ma jirto", en: "No events yet" },
  confirm: { so: "Xaqiiji", en: "Confirm" },
  reject: { so: "Diid", en: "Reject" },
  reasonLabel: { so: "Sabab qoran (waajib ah marka la xaqiijinayo ama la diidayo)", en: "Written reason (required to confirm or reject)" },
  download: { so: "Soo deji sawirka", en: "Download snapshot" },
};

/** Source badge for an archive card: LIVE, VIDEO DEMO or MANUAL; demo and manual are never presented as real CCTV evidence. */
export function sourceBadge(source: EvidenceInfo["source"]): { text: string; kind: "live" | "demo" | "manual" | "none"; realCctv: boolean } {
  if (source === "live") return { text: "LIVE", kind: "live", realCctv: true };
  if (source === "demo") return { text: "VIDEO DEMO", kind: "demo", realCctv: false };
  if (source === "manual") return { text: "MANUAL", kind: "manual", realCctv: false };
  return { text: "", kind: "none", realCctv: false };
}

export const ARCHIVE_STATUS: { value: string; so: string; en: string }[] = [
  { value: "", so: "Dhammaan", en: "All" },
  { value: "pending", so: "sugaya xaqiijin", en: "awaiting verification" },
  { value: "confirmed", so: "la xaqiijiyey", en: "confirmed" },
  { value: "rejected", so: "la diiday", en: "rejected" },
  { value: "none", so: "lama aqoonsan", en: "not identified" },
];

export const PAGE_LABEL = (page: number, pages: number, total: number): string => `${total} · ${page}/${Math.max(pages, 1)}`;
