"""Phase 2: photo preview/validate-then-confirm, size/dimension/decode-bomb limits, atomic replacement, consent cleanup."""
import os
import struct

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import db as dbm
from app.config import settings
from app.main import app
from conftest import img


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), 1)


def png(arr):
    return cv2.imencode(".png", arr)[1].tobytes()


def validate(c, code, data, name="p.jpg"):
    return c.post(f"/api/students/{student(c, code)['id']}/photo/validate", files=img(name, data))


def replace(c, code, data, name="p.jpg"):
    return c.put(f"/api/students/{student(c, code)['id']}/photo", files=img(name, data))


def enroll(c, code, data):
    r = c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img("a.jpg", data))
    assert r.status_code == 200, r.text


def audit_rows(c):
    return c.get("/api/audit?limit=300").json()


# ---- preview step: validate persists nothing, confirm persists
def test_validate_is_a_dry_run_and_confirm_persists(client, lena):
    v = validate(client, "DEMO-1001", lena)
    assert v.status_code == 200 and v.json()["ok"] is True
    checks = v.json()["checks"]
    assert checks["faces"] == 1 and checks["duplicate_identity"] == "none" and checks["decoded"] == "ok"
    s = student(client, "DEMO-1001")
    assert s["templates"] == 0 and s["photo_ids"] == []  # preview stored nothing
    enroll(client, "DEMO-1001", lena)                     # explicit confirm
    s = student(client, "DEMO-1001")
    assert s["templates"] == 1 and len(s["photo_ids"]) == 1


def test_validate_reports_each_failure_clearly_and_stores_nothing(client, lena):
    a = decode(lena)
    cases = {
        "image_too_small": png(cv2.resize(a, (100, 100))),
        "no_face": png(np.full((400, 400, 3), 120, np.uint8)),
        "multiple_faces": png(np.hstack([a, a])),
        "bad_format": b"GIF89a" + b"\x00" * 300,
        "corrupt_image": b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 300, 300) + b"\x08\x02\x00\x00\x00" + b"junk" * 50,
        "empty_file": b"",
    }
    for reason, data in cases.items():
        r = validate(client, "DEMO-1001", data)
        assert r.status_code == 200 and r.json()["ok"] is False and r.json()["reason"] == reason, (reason, r.text)
        assert r.json()["message"]
    s = student(client, "DEMO-1001")
    assert s["templates"] == 0 and s["photo_ids"] == []


def test_file_size_limit(client):
    big = b"\xff\xd8\xff" + b"\x00" * (20 * 1024 * 1024 + 10)
    assert validate(client, "DEMO-1001", big).status_code == 413
    assert client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", big)).status_code == 413


def test_dimension_limits_checked_from_header_before_decoding(client, monkeypatch):
    # header claims 20000x20000 but carries no pixels: must be refused without any decode attempt
    lie = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 20000, 20000) + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00"
    r = validate(client, "DEMO-1001", lie)
    assert r.json()["reason"] == "image_too_large" and "megapixels" in r.json()["message"]
    from app import face
    monkeypatch.setattr(face.cv2, "imdecode", lambda *a, **k: (_ for _ in ()).throw(AssertionError("decoded!")))
    assert validate(client, "DEMO-1001", lie).json()["reason"] == "image_too_large"
    tiny = png(np.zeros((150, 600, 3), np.uint8))
    assert validate(client, "DEMO-1001", tiny).json()["reason"] == "image_too_small"  # min side 200


def test_decompression_bomb_is_refused_cheaply(client, lena):
    bomb = png(np.zeros((8000, 8000), np.uint8))  # tiny file, 64 megapixels once decoded (limit: MAX_IMAGE_MEGAPIXELS, default 50)
    assert len(bomb) < 200_000
    assert validate(client, "DEMO-1001", bomb).json()["reason"] == "image_too_large"
    # the live recognition path refuses it too, as a technical event, never a result
    cam = next(c for c in client.get("/api/cameras").json() if c["code"] == "CAM-01")
    res = client.post("/api/recognize", data={"camera_id": cam["id"]}, files=img("f.png", bomb)).json()
    assert res["outcome"] == "technical" and res["event"]["student"] is None


def test_jpeg_dimension_header_parsed(client, lena):
    from app import face
    assert face.image_dims(lena) == (512, 512)
    assert face.image_dims(png(np.zeros((300, 400, 3), np.uint8))) == (400, 300)
    assert face.image_dims(b"not an image") is None


# ---- permissions and consent on the new endpoints
def test_photo_endpoints_require_admin_and_consent(client, lena):
    created = client.post("/api/students", json={"student_code": "NEW-7", "full_name": "N", "branch_id": 1}).json()
    for call in (lambda: client.post(f"/api/students/{created['id']}/photo/validate", files=img("a.jpg", lena)),
                 lambda: client.put(f"/api/students/{created['id']}/photo", files=img("a.jpg", lena))):
        r = call()
        assert r.status_code == 409 and "consent" in r.json()["detail"].lower()
    s = student(client, "DEMO-1001")
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert rv.post(f"/api/students/{s['id']}/photo/validate", files=img("a.jpg", lena)).status_code == 403
        assert rv.put(f"/api/students/{s['id']}/photo", files=img("a.jpg", lena)).status_code == 403
    with TestClient(app) as anon:
        assert anon.put(f"/api/students/{s['id']}/photo", files=img("a.jpg", lena)).status_code == 401
    client.post(f"/api/students/{s['id']}/status", json={"status": "inactive"})
    assert replace(client, "DEMO-1001", lena).status_code == 409


# ---- safe replacement
def test_replacement_swaps_template_and_photo_and_is_audited(client, lena):
    enroll(client, "DEMO-1001", lena)
    before = student(client, "DEMO-1001")
    second = cv2.imencode(".jpg", cv2.resize(decode(lena), None, fx=0.85, fy=0.85))[1].tobytes()
    r = replace(client, "DEMO-1001", second)
    assert r.status_code == 200 and r.json()["templates"] == 1
    after = student(client, "DEMO-1001")
    assert after["templates"] == 1 and len(after["photo_ids"]) == 1
    assert after["photo_ids"] != before["photo_ids"]  # a new photo row replaced the old one
    assert client.get(f"/api/students/{after['id']}/photos/{after['photo_ids'][0]}").content[:2] == b"\xff\xd8"
    cam = next(c for c in client.get("/api/cameras").json() if c["code"] == "CAM-01")
    assert client.post("/api/recognize", data={"camera_id": cam["id"]}, files=img("f.jpg", lena)).json()["outcome"] == "normal"
    row = next(a for a in audit_rows(client) if a["action"] == f"photo replaced for person {after['id']}")
    assert row["actor"] == "admin" and row["detail"] == "templates 1->1, photos 1->1" and row["ts"]


def test_replacing_with_the_same_persons_own_face_is_not_a_duplicate(client, lena):
    enroll(client, "DEMO-1001", lena)
    assert replace(client, "DEMO-1001", lena).status_code == 200


def test_failed_validation_keeps_old_template_and_photo(client, lena):
    enroll(client, "DEMO-1001", lena)
    before = student(client, "DEMO-1001")
    for data in (np.full((400, 400, 3), 120, np.uint8), None):
        payload = png(data) if data is not None else b"GIF89a" + b"\x00" * 100
        r = replace(client, "DEMO-1001", payload)
        assert r.status_code in (415, 422)
        after = student(client, "DEMO-1001")
        assert after["templates"] == before["templates"] and after["photo_ids"] == before["photo_ids"]
    assert any(a["action"].startswith("photo replacement rejected") for a in audit_rows(client))


def test_replacement_cannot_steal_another_persons_face(client, lena):
    enroll(client, "DEMO-1001", lena)
    enroll_other = client.post(f"/api/students/{student(client, 'DEMO-2001')['id']}/enroll",
                               files=img("a.jpg", cv2.imencode(".jpg", cv2.flip(decode(lena), 1))[1].tobytes()))
    # a mirrored face may or may not match; force a clean second identity instead through relaxed duplicate test
    r = replace(client, "DEMO-2001", lena)
    assert r.status_code == 422 and r.json()["detail"]["reason"] == "duplicate_identity"
    assert student(client, "DEMO-1001")["templates"] == 1
    assert enroll_other.status_code in (200, 422)


def test_storage_failure_rolls_back_and_old_data_survives(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    before = student(client, "DEMO-1001")
    orig, calls = Session.commit, {"n": 0}

    def boom(self):
        calls["n"] += 1
        if calls["n"] == 1:  # the replacement swap commit
            raise RuntimeError("disk full")
        return orig(self)

    monkeypatch.setattr(Session, "commit", boom)
    r = replace(client, "DEMO-1001", lena)
    monkeypatch.setattr(Session, "commit", orig)
    assert r.status_code == 500 and r.json()["detail"]["reason"] == "storage_error" and "kept" in r.json()["detail"]["message"]
    after = student(client, "DEMO-1001")
    assert after["templates"] == 1 and after["photo_ids"] == before["photo_ids"]
    cam = next(c for c in client.get("/api/cameras").json() if c["code"] == "CAM-01")
    assert client.post("/api/recognize", data={"camera_id": cam["id"]}, files=img("f.jpg", lena)).json()["outcome"] == "normal"


def test_encryption_failure_before_swap_keeps_old_data(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    before = student(client, "DEMO-1001")
    from app import crypto
    monkeypatch.setattr(crypto, "encrypt", lambda b: (_ for _ in ()).throw(RuntimeError("key unavailable")))
    r = replace(client, "DEMO-1001", lena)
    monkeypatch.undo()
    assert r.status_code == 500
    assert student(client, "DEMO-1001")["photo_ids"] == before["photo_ids"] and student(client, "DEMO-1001")["templates"] == 1


# ---- consent changes: audit + secure erasure incl. evidence frames
def put_consent(c, code, status):
    s = student(c, code)
    return c.put(f"/api/students/{s['id']}", json={"student_code": s["student_code"], "full_name": s["full_name"],
                                                    "branch_id": s["branch"]["id"], "consent_status": status}).json()


def test_consent_withdrawal_erases_templates_photos_and_evidence_and_is_audited(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "evidence_enabled", True)
    enroll(client, "DEMO-1001", lena)
    cam = next(c for c in client.get("/api/cameras").json() if c["code"] == "CAM-01")
    ev = client.post("/api/recognize", data={"camera_id": cam["id"]}, files=img("f.jpg", lena)).json()["event"]
    assert ev["has_evidence"] and client.get(f"/api/events/{ev['id']}/evidence").status_code == 200
    out = put_consent(client, "DEMO-1001", "withdrawn")
    assert out["templates"] == 0 and out["photo_ids"] == [] and out["monitoring"] == "Consent withdrawn"
    assert client.get(f"/api/events/{ev['id']}/evidence").status_code == 404
    # the person's location history is removed with the withdrawal (not merely hidden)
    assert all(e["id"] != ev["id"] for e in client.get("/api/events?limit=100").json())
    row = next(a for a in audit_rows(client) if a["action"] == f"consent change person {out['id']}")
    assert row["detail"] == "granted->withdrawn, erased templates=1 photos=1 evidence_frames=1, sightings=2" and row["actor"] == "admin"  # 1 recognition + the seeded sample record


def test_consent_grant_is_audited_with_old_and_new_state(client):
    s = client.post("/api/students", json={"student_code": "NEW-8", "full_name": "N", "branch_id": 1}).json()
    out = client.put(f"/api/students/{s['id']}", json={"student_code": "NEW-8", "full_name": "N", "branch_id": 1,
                                                      "consent_status": "granted"}).json()
    assert out["consent_recorded_by"] == "admin" and out["consent_recorded_at"]
    row = next(a for a in audit_rows(client) if a["action"] == f"consent change person {s['id']}")
    assert row["detail"] == "unrecorded->granted"
    # re-saving the same state is not a change and creates no new consent entry
    client.put(f"/api/students/{s['id']}", json={"student_code": "NEW-8", "full_name": "N2", "branch_id": 1, "consent_status": "granted"})
    assert sum(a["action"] == f"consent change person {s['id']}" for a in audit_rows(client)) == 1


@pytest.mark.skipif(bool(os.getenv("TEST_DATABASE_URL", "").strip()),
                    reason="SQLite PRAGMAs; Postgres has no secure_delete (see docs/CLOUD_ARCHITECTURE.md section 4.4)")
def test_secure_delete_is_enabled_on_every_connection(client):
    with dbm.session_factory(system=True) as s:
        assert s.execute(text("PRAGMA secure_delete")).scalar() == 1
        assert s.execute(text("PRAGMA foreign_keys")).scalar() == 1


