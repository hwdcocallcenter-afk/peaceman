import type { RecognizeResult, TrackView } from "./api";

const QUALITY_HINT: Record<string, string> = {
  too_blurry: "moving too fast to read", face_too_small: "too far away", not_frontal: "turned away",
  bad_lighting: "lighting too dark or bright", low_detection_score: "unclear", multiple_faces: "",
};

/** The label for one tracked face. A name or code is shown ONLY for a confirmed match; never "suspicious". */
export function trackLabel(t: TrackView): { text: string; tone: "ok" | "wait" | "neutral" } {
  if (t.status === "matched" && t.student_code) return { text: `Registered: ${t.student_code}`, tone: "ok" };
  if (t.status === "unknown") return { text: "Unknown (not a registered person)", tone: "neutral" };
  const why = !t.usable && t.quality ? QUALITY_HINT[t.quality] : "";
  const count = t.frames_matched > 0 ? ` ${t.frames_matched}/${t.frames_needed}` : "";
  return { text: `Recognizing…${count}${why ? ` (${why})` : ""}`, tone: "wait" };
}

/** What one scanned frame meant. The four cases the operator must never confuse, plus the in-between "confirming". */
export type ScanKind = "no_face" | "face_unusable" | "unmatched" | "matched" | "confirming" | "system";

export interface ScanSummary { kind: ScanKind; title: string; detail: string }

const FRAME_HINT = (f: RecognizeResult["frame"]): string => {
  if (!f) return "";
  if (f.matches_browser === false && f.browser) return ` The picture the server decoded (${f.width}x${f.height}, brightness ${f.brightness}) is not the one the browser drew (${f.browser.width}x${f.browser.height}, brightness ${f.browser.brightness}).`;
  if (f.found_when_rotated) return ` A face appears if the picture is turned (${Object.keys(f.found_when_rotated).join(", ")}): the camera image is rotated.`;
  if (f.brightness < 40) return " The picture is very dark: add light in front of the face.";
  if (f.brightness > 220) return " The picture is very bright: reduce glare or backlight.";
  if (f.weak_candidates > 0) return ` Something face-like was seen but too faint to use (confidence ${f.best_candidate_score}): face the camera directly and move closer.`;
  return " Nothing face-like was seen in the picture: step into view, facing the camera.";
};

/** Wording for the Cameras card. A frame with no usable face records nothing; "unmatched" is NOT an accusation. */
export function summarizeScan(r: RecognizeResult): ScanSummary {
  switch (r.outcome) {
    case "rejected":
      return r.stage === "no_face" || r.reason === "no_face"
        ? { kind: "no_face", title: "No face detected", detail: `The camera is working, but no face was found in this picture.${FRAME_HINT(r.frame)}` }
        : { kind: "face_unusable", title: "Face found but not usable", detail: `${r.message ?? "The face did not pass the quality checks."} Nothing was identified or recorded.` };
    case "unrecognized":
      return { kind: "unmatched", title: "Face detected, not matched", detail: "A face was seen that is not a registered person. This is not a security finding by itself." };
    case "normal": case "cross_branch": case "rule_match":
      return { kind: "matched", title: "Registered person matched", detail: "Provisional match; an administrator must review it." };
    case "pending":
      return { kind: "confirming", title: "Possible match, confirming", detail: r.message ?? "" };
    default:
      return { kind: "system", title: "System or camera problem", detail: r.event?.detail ?? r.message ?? "The frame could not be processed." };
  }
}
