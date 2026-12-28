/** Plain-language status of an uploaded photo, from the server's /photo/validate answer. Upload and recognition are separate. */
export type PhotoStatus = { label: string; kind: "ready" | "not_ready" | "rejected" };

const NOT_READY: Record<string, string> = {
  no_face: "No face detected",
  multiple_faces: "Multiple faces detected",
  face_too_small: "Low image quality",
  low_detection_score: "Low image quality",
  bad_lighting: "Low image quality",
  too_blurry: "Low image quality",
  not_frontal: "Low image quality",
  image_too_small: "Low image quality",
  model_unavailable: "Low image quality",
};

export function photoStatus(c: { ok: boolean; storable?: boolean; reason?: string }): PhotoStatus {
  if (c.ok) return { label: "Ready for recognition", kind: "ready" };
  if (c.storable && c.reason && NOT_READY[c.reason]) return { label: NOT_READY[c.reason], kind: "not_ready" };
  return { label: "Cannot be used", kind: "rejected" };
}
