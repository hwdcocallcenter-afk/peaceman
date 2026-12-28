import test from "node:test";
import assert from "node:assert/strict";
import { photoStatus } from "../src/photoStatus.ts";

test("the four photo status labels", () => {
  assert.equal(photoStatus({ ok: true }).label, "Ready for recognition");
  assert.equal(photoStatus({ ok: false, storable: true, reason: "no_face" }).label, "No face detected");
  assert.equal(photoStatus({ ok: false, storable: true, reason: "multiple_faces" }).label, "Multiple faces detected");
  for (const r of ["too_blurry", "bad_lighting", "face_too_small", "low_detection_score", "not_frontal", "image_too_small"])
    assert.equal(photoStatus({ ok: false, storable: true, reason: r }).label, "Low image quality", r);
});

test("files that are not valid images are not labelled as photos", () => {
  assert.equal(photoStatus({ ok: false, storable: false, reason: "bad_format" }).kind, "rejected");
  assert.equal(photoStatus({ ok: false, reason: "corrupt_image" }).kind, "rejected");
});
