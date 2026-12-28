import test from "node:test";
import assert from "node:assert/strict";
import type { CameraGroup } from "../src/groupsView.ts";
import { activeFaultRecipients, needsMove, permissionSummary, validMobile } from "../src/groupsView.ts";

const cam = (id: number) => ({ id, code: `CAM-0${id}`, name: "", source_type: "rtsp", status: "online" });
const grp = (id: number, cams: number[], active = true, officers: CameraGroup["officers"] = []): CameraGroup =>
  ({ id, name: `G${id}`, description: "", active, cameras: cams.map(cam), officers, created_at: null, updated_at: null });
const off = (active: boolean, fault: boolean) => ({ officer_id: 1, full_name: "O", designation: "D", officer_active: active, receive_fault: fault, receive_investigation: false, view_evidence: false });

test("mobile numbers must be international", () => {
  assert.ok(validMobile("+252612345678"));
  assert.ok(!validMobile("0612345678") && !validMobile("+0123456789") && !validMobile("+25261") && !validMobile(""));
});

test("a camera in another group needs an explicit move; a free one or one already here does not", () => {
  const gs = [grp(1, [1, 2]), grp(2, [3])];
  assert.equal(needsMove(3, gs, 1)?.id, 2);
  assert.equal(needsMove(1, gs, 1), undefined);
  assert.equal(needsMove(9, gs, 1), undefined);
});

test("permission wording", () => {
  assert.equal(permissionSummary({ receive_fault: true, receive_investigation: false, view_evidence: false }), "camera faults");
  assert.equal(permissionSummary({ receive_fault: false, receive_investigation: false, view_evidence: false }), "no notifications");
});

test("only active officers with the fault permission in an active group would be told", () => {
  assert.equal(activeFaultRecipients(grp(1, [1], true, [off(true, true), off(false, true), off(true, false)])).length, 1);
  assert.equal(activeFaultRecipients(grp(1, [1], false, [off(true, true)])).length, 0);
});
