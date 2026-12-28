"""Regression: an enrolled person shown as "Unidentified face (no match)".

Reproduces the real case found in the user's registry: face data enrolled and stored correctly, but the record was
"Review pending" with an expired authorisation, so ZERO templates were eligible and every frame was (correctly) left
unidentified. The protection is intentional; the failure was that nothing said why. These tests pin down both halves:
ineligible records are still never matched, and the reason is now reported (counts only), and a corrected record matches
a DIFFERENT image of the same person while an unknown person still gets no identity and no alert.
"""
import logging

import cv2
import numpy as np

from app.config import settings
from conftest import img


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def cam(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), 1)


def jpg(a):
    return cv2.imencode(".jpg", a)[1].tobytes()


def recognize(c, code, data):
    return c.post("/api/recognize", data={"camera_id": cam(c, code)["id"], "input_source": "live"}, files=img("f.jpg", data)).json()


def edit(c, code, **fields):
    s = student(c, code)
    body = {"student_code": s["student_code"], "full_name": s["full_name"], "branch_id": s["branch"]["id"], **fields}
    r = c.put(f"/api/students/{s['id']}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def different_image_of_same_person(lena):
    """Not the enrollment photo: resized, darker, re-compressed."""
    a = cv2.convertScaleAbs(cv2.resize(decode(lena), None, fx=0.85, fy=0.85), alpha=0.8, beta=0)
    return cv2.imencode(".jpg", a, [cv2.IMWRITE_JPEG_QUALITY, 60])[1].tobytes()


def test_reproduces_user_case_pending_and_expired_record_is_not_matched_and_says_why(client, lena, caplog):
    assert client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena)).status_code == 200
    # the shape of the real record: authorised Jan-Feb 2026 (expired), review still pending
    edit(client, "DEMO-1001", review_status="pending", valid_from="2026-01-11", expires_at="2026-02-11")
    assert student(client, "DEMO-1001")["monitoring"] in ("Review pending", "Expired")
    other_image = different_image_of_same_person(lena)
    with caplog.at_level(logging.INFO, logger="recognition"):
        res = recognize(client, "CAM-01", other_image)
    # still protected: no identity, no alert
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res.get("alert_id") is None
    d = res["diagnostics"]
    assert d["enrolled_templates"] == 1 and d["eligible_templates"] == 0 and d["best_similarity"] is None
    assert sum(d["skipped_records"].values()) == 1 and set(d["skipped_records"]) <= {"Review pending", "Expired"}
    # safe log line: counts and reasons only
    line = next(r.getMessage() for r in caplog.records if r.name == "recognition")
    assert "eligible_templates=0" in line and "enrolled_templates=1" in line
    for secret in ("Ava", "Thornton", "DEMO-1001", "gAAAA", "embedding", "pw-test"):
        assert secret not in line


def test_each_ineligibility_reason_is_reported_and_none_of_them_matches(client, lena):
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena))
    other = different_image_of_same_person(lena)
    for fields, label in (({"review_status": "pending"}, "Review pending"), ({"review_status": "rejected"}, "Rejected"),
                          ({"review_status": "approved", "expires_at": "2026-02-11"}, "Expired"),
                          ({"expires_at": None, "valid_from": "2999-01-01"}, "Not yet valid"),
                          ({"valid_from": None, "consent_status": "withdrawn"}, "Consent withdrawn")):
        edit(client, "DEMO-1001", **fields)
        res = recognize(client, "CAM-01", other)
        assert res["event"]["student"] is None and res.get("alert_id") is None, label
        if label != "Consent withdrawn":  # withdrawal erases the template; the others keep it but ineligible
            assert res["diagnostics"]["skipped_records"] == {label: 1}, (label, res["diagnostics"])
        else:
            assert res["diagnostics"]["enrolled_templates"] == 0


def test_site_list_no_longer_hides_a_person_from_a_camera(client, lena):
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena))
    lake = next(b["id"] for b in client.get("/api/branches").json() if b["name"] == "Lakeview Campus")
    edit(client, "DEMO-1001", applicable_branch_ids=[lake])
    res = recognize(client, "CAM-01", different_image_of_same_person(lena))  # CAM-01 is at Riverside: matched regardless of the list
    assert res["event"]["student"]["student_code"] == "DEMO-1001" and res["diagnostics"]["skipped_records"] == {}


def test_corrected_record_matches_a_different_image_of_the_same_person(client, lena):
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena))
    edit(client, "DEMO-1001", review_status="pending", expires_at="2026-02-11")
    other = different_image_of_same_person(lena)
    assert recognize(client, "CAM-01", other)["event"]["student"] is None
    edit(client, "DEMO-1001", review_status="approved", expires_at=None)  # what the admin must do in Registry -> Edit
    assert student(client, "DEMO-1001")["monitoring"] == "Active"
    res = recognize(client, "CAM-02", other)  # a different camera => a new visit
    assert res["outcome"] in ("normal", "cross_branch")
    assert res["event"]["student"]["student_code"] == "DEMO-1001" and res["alert_id"]
    assert res["diagnostics"]["eligible_templates"] == 1 and res["diagnostics"]["best_similarity"] > settings.similarity_threshold
    assert res["event"]["similarity"] > settings.similarity_threshold


def test_unknown_person_still_gets_no_identity_and_no_alert_when_everything_is_eligible(client, lena, messi, relaxed_gates):
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena))
    stranger = jpg(cv2.resize(decode(messi), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
    res = recognize(client, "CAM-01", stranger)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res.get("alert_id") is None
    d = res["diagnostics"]
    assert d["eligible_templates"] == 1 and d["best_similarity"] < settings.similarity_threshold
    assert res["event"]["similarity"] is None and res["event"]["has_evidence"] is False  # nothing about the stranger is stored


def test_diagnostics_can_be_switched_off_and_are_rate_limited(client, lena, caplog, monkeypatch):
    from app import service
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena))
    other = different_image_of_same_person(lena)
    with caplog.at_level(logging.INFO, logger="recognition"):
        recognize(client, "CAM-01", other)
        recognize(client, "CAM-01", other)
        recognize(client, "CAM-01", other)
    assert len([r for r in caplog.records if r.name == "recognition"]) == 1  # one line per camera per 5 s
    caplog.clear()
    service._diag_last.clear()
    monkeypatch.setattr(settings, "recognition_diagnostics", False)
    with caplog.at_level(logging.INFO, logger="recognition"):
        recognize(client, "CAM-04", other)
    assert not [r for r in caplog.records if r.name == "recognition"]

