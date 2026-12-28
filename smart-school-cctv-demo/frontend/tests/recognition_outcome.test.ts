import test from "node:test";
import assert from "node:assert/strict";
import { summarizeScan, trackLabel } from "../src/recognitionOutcome.ts";

const frame = (over = {}) => ({ width: 1280, height: 720, brightness: 120, contrast: 40, weak_candidates: 0, best_candidate_score: null, ...over });

test("no face, unusable face, unmatched face, registered match and system error are five different messages", () => {
  const kinds = [
    summarizeScan({ outcome: "rejected", stage: "no_face", reason: "no_face", frame: frame() }),
    summarizeScan({ outcome: "rejected", stage: "face_rejected", reason: "too_blurry", message: "Image too blurry." }),
    summarizeScan({ outcome: "unrecognized" }),
    summarizeScan({ outcome: "normal" }),
    summarizeScan({ outcome: "technical" }),
  ];
  assert.deepEqual(kinds.map((k) => k.kind), ["no_face", "face_unusable", "unmatched", "matched", "system"]);
  assert.equal(new Set(kinds.map((k) => k.title)).size, 5);
});

test("an unmatched face is never described as suspicious or a threat", () => {
  const s = summarizeScan({ outcome: "unrecognized" });
  assert.doesNotMatch(`${s.title} ${s.detail}`, /suspicious|intruder|threat|unauthori[sz]ed/i);
  assert.match(s.detail, /not a security finding/);
});

test("the no-face message says why, from the measured frame, without inventing a cause", () => {
  assert.match(summarizeScan({ outcome: "rejected", stage: "no_face", frame: frame({ brightness: 20 }) }).detail, /very dark/);
  assert.match(summarizeScan({ outcome: "rejected", stage: "no_face", frame: frame({ brightness: 240 }) }).detail, /very bright/);
  assert.match(summarizeScan({ outcome: "rejected", stage: "no_face", frame: frame({ weak_candidates: 1, best_candidate_score: 0.4 }) }).detail, /too faint.*0\.4/);
  assert.match(summarizeScan({ outcome: "rejected", stage: "no_face", frame: frame() }).detail, /Nothing face-like/);
  assert.doesNotMatch(summarizeScan({ outcome: "rejected", stage: "no_face", frame: null }).detail, /dark|bright|faint/);
});

test("a mismatch between the browser picture and the decoded picture is called out with both sets of numbers", () => {
  const s = summarizeScan({ outcome: "rejected", stage: "no_face", frame: frame({ brightness: 3, matches_browser: false, browser: { width: 1280, height: 720, brightness: 140 } }) });
  assert.match(s.detail, /not the one the browser drew/);
  assert.match(s.detail, /brightness 3/);
  assert.match(s.detail, /brightness 140/);
});

test("a rotated camera image is named as such", () => {
  const s = summarizeScan({ outcome: "rejected", stage: "no_face", frame: frame({ found_when_rotated: { "90_cw": 1 } }) });
  assert.match(s.detail, /rotated/);
});

const track = (over = {}) => ({ track: 1, status: "recognizing" as const, box: [0, 0, 100, 100], usable: true, quality: null,
  frames_matched: 0, frames_needed: 2, student_code: null, outcome: null, ...over });

test("per-face labels: a code only for a confirmed match, otherwise Recognizing… or Unknown, never suspicious", () => {
  assert.equal(trackLabel(track({ status: "matched", student_code: "DEMO-1001" })).text, "Registered: DEMO-1001");
  assert.equal(trackLabel(track({ status: "matched", student_code: null })).tone, "wait");  // no code: never implies a name
  assert.match(trackLabel(track({ frames_matched: 1 })).text, /^Recognizing… 1\/2$/);
  assert.match(trackLabel(track({ usable: false, quality: "too_blurry" })).text, /moving too fast/);
  const u = trackLabel(track({ status: "unknown" }));
  assert.equal(u.tone, "neutral");
  for (const s of ["recognizing", "unknown", "matched"] as const) {
    assert.doesNotMatch(trackLabel(track({ status: s, student_code: s === "matched" ? "X" : null })).text, /suspicious|intruder|threat/i);
  }
});