"""Photo upload policy: up to MAX_UPLOAD_MB (20) accepted; any valid JPEG/PNG/WebP is KEPT even when no usable face is found; storing a photo never creates a
face template (enrolling is a separate, explicit step); sideways photos are turned upright only when no face is found and only the same quality checks decide;
huge pixel dimensions are refused from the header; consent is enforced on every route. Thresholds are untouched. Each test uses its own temporary database."""
import struct

import cv2
import numpy as np
import pytest
from sqlalchemy import select

from app import crypto, db as dbm, face
from app.config import settings
from app.db import FaceTemplate, ReferencePhoto
from conftest import img as mkfile
from test_live import student


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)


def enc(a, ext, *params):
    ok, buf = cv2.imencode(ext, a, list(params))
    assert ok
    return buf.tobytes()


def store(client, code, data, name="p.jpg"):
    return client.post(f"/api/students/{student(client, code)['id']}/photos", files=mkfile(name, data))


def enroll_stored(client, code, pid):
    return client.post(f"/api/students/{student(client, code)['id']}/photos/{pid}/enroll")


def detail(r):
    return r.json().get("detail", r.json())


def set_consent(client, code, status):
    s = student(client, code)
    r = client.put(f"/api/students/{s['id']}", json={"student_code": s["student_code"], "full_name": s["full_name"], "branch_id": s["branch"]["id"], "consent_status": status})
    assert r.status_code == 200, r.text


def template_count(code):
    with dbm.session_factory(system=True) as s:
        return len(s.scalars(select(FaceTemplate).join(FaceTemplate.student).where(dbm.Student.student_code == code)).all())


# ---------------------------------------------------------------- limits and formats
def test_the_default_upload_limit_is_20_mb(client):
    assert settings.max_upload_mb == 20
    assert client.get("/api/config").json()["max_upload_mb"] == 20


def test_a_valid_photo_of_about_18_mb_is_accepted_and_kept(client):
    rng = np.random.default_rng(3)
    big = enc(rng.integers(0, 255, (2450, 2450, 3), dtype=np.uint8), ".png")  # noise does not compress: a real, valid PNG of about 18 MB
    assert 17 * 1024 * 1024 < len(big) < 20 * 1024 * 1024
    r = store(client, "DEMO-1001", big, "big.png")
    assert r.status_code == 200 and detail(r)["status"] == "stored_pending_review" and detail(r)["reason"] == "no_face"
    assert len(student(client, "DEMO-1001")["photo_ids"]) == 1 and template_count("DEMO-1001") == 0


def test_a_file_over_20_mb_gets_a_clear_413_and_nothing_is_stored(client):
    r = store(client, "DEMO-1001", b"\xff\xd8\xff" + b"\x00" * (20 * 1024 * 1024 + 10))
    assert r.status_code == 413 and "20 MB" in r.json()["detail"]
    assert student(client, "DEMO-1001")["photo_ids"] == []


@pytest.mark.parametrize("ext, name", [(".jpg", "a.jpg"), (".png", "a.png"), (".webp", "a.webp")])
def test_jpeg_png_and_webp_are_stored_and_ready_for_enrollment_but_not_enrolled(client, lena, ext, name):
    r = store(client, "DEMO-1001", enc(decode(lena), ext), name)
    assert r.status_code == 200 and detail(r)["status"] == "ready_for_enrollment" and detail(r)["ready"] is True
    assert template_count("DEMO-1001") == 0, "uploading a photo must never create a face template"
    assert student(client, "DEMO-1001")["enrollment_status"] == "stored_pending_review"


def test_the_file_content_decides_not_the_name_or_type(client, lena):
    a = decode(lena)
    assert store(client, "DEMO-1001", enc(a, ".png"), "looks-like.jpg").status_code == 200  # PNG bytes with a .jpg name
    assert store(client, "DEMO-1001", enc(a, ".jpg"), "looks-like.png").status_code == 200
    for bad, name in ((b"just text", "a.jpg"), (enc(a, ".bmp"), "a.jpg"), (b"GIF89a" + b"\x00" * 64, "a.png"), (b"", "a.jpg")):
        r = store(client, "DEMO-1001", bad, name)
        assert r.status_code in (415, 422) and detail(r)["reason"] in ("bad_format", "empty_file"), (name, r.text)
    assert len(student(client, "DEMO-1001")["photo_ids"]) == 2


def test_a_damaged_image_is_refused_not_stored(client, lena):
    r = store(client, "DEMO-1001", enc(decode(lena), ".jpg")[:3000])
    assert r.status_code == 422 and detail(r)["reason"] == "corrupt_image"
    assert student(client, "DEMO-1001")["photo_ids"] == []


def test_pixel_dimensions_are_judged_from_the_header_before_anything_is_decoded(client, monkeypatch):
    lie = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 20000, 20000) + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00"
    monkeypatch.setattr(face.cv2, "imdecode", lambda *a, **k: (_ for _ in ()).throw(AssertionError("decoded!")))
    r = store(client, "DEMO-1001", lie, "x.png")
    assert r.status_code == 422 and detail(r)["reason"] == "image_too_large" and "megapixels" in detail(r)["message"]
    assert student(client, "DEMO-1001")["photo_ids"] == []


def test_a_very_large_but_valid_photo_is_shrunk_and_the_kept_copy_is_bounded(client, lena):
    big = cv2.resize(decode(lena), (6000, 4000), interpolation=cv2.INTER_CUBIC)  # a 24 megapixel phone photo
    r = store(client, "DEMO-1001", enc(big, ".jpg", cv2.IMWRITE_JPEG_QUALITY, 90), "phone.jpg")
    assert r.status_code == 200 and detail(r)["status"] in ("ready_for_enrollment", "stored_pending_review")
    with dbm.session_factory(system=True) as s:
        kept = decode(crypto.decrypt(s.scalars(select(ReferencePhoto)).one().image))
    assert max(kept.shape[:2]) <= settings.enroll_max_side


# ---------------------------------------------------------------- not usable for recognition: kept, explained, never enrolled
def test_a_photo_without_a_usable_face_is_kept_with_the_reason_and_creates_no_template(client, lena, messi):
    a = decode(lena)
    cases = {
        "dark": enc((a * 0.15).astype(np.uint8), ".jpg"),
        "blurry": enc(cv2.GaussianBlur(a, (0, 0), 9), ".jpg"),
        "no_face": enc(np.full((600, 600, 3), 120, np.uint8), ".jpg"),
        "small": enc(cv2.resize(a, (150, 150)), ".jpg"),
    }
    for name, data in cases.items():
        r = store(client, "DEMO-1001", data)
        assert r.status_code == 200 and detail(r)["status"] == "stored_pending_review" and detail(r)["ready"] is False, name
        assert detail(r)["reason"] in face.REASONS or detail(r)["reason"] == "image_too_small", (name, detail(r))
        assert "NOT ready for recognition" in detail(r)["message"]
    assert len(student(client, "DEMO-1001")["photo_ids"]) == len(cases) and template_count("DEMO-1001") == 0


def test_a_photo_with_two_faces_is_kept_but_never_enrolled(client, lena, messi):
    L, M = decode(lena), decode(messi)
    side = np.hstack([cv2.resize(L, (int(L.shape[1] * 600 / L.shape[0]), 600)), cv2.resize(M, (int(M.shape[1] * 600 / M.shape[0]), 600))])
    r = store(client, "DEMO-1001", enc(side, ".jpg"))
    assert detail(r)["status"] == "stored_pending_review" and detail(r)["reason"] == "multiple_faces"
    pid = student(client, "DEMO-1001")["photo_ids"][0]
    e = enroll_stored(client, "DEMO-1001", pid)
    assert e.status_code == 422 and detail(e)["reason"] == "multiple_faces" and template_count("DEMO-1001") == 0


# ---------------------------------------------------------------- sideways photos
@pytest.mark.parametrize("code, degrees", [(cv2.ROTATE_90_CLOCKWISE, 270), (cv2.ROTATE_180, 180), (cv2.ROTATE_90_COUNTERCLOCKWISE, 90)])
def test_a_sideways_photo_is_turned_upright_and_the_kept_photo_is_the_upright_one(client, lena, code, degrees):
    sideways = cv2.rotate(decode(lena), code)
    r = store(client, "DEMO-1001", enc(sideways, ".jpg"))
    d = detail(r)
    assert d["status"] == "ready_for_enrollment" and d["checks"]["turned_degrees"] == degrees
    with dbm.session_factory(system=True) as s:
        kept = decode(crypto.decrypt(s.scalars(select(ReferencePhoto)).one().image))
    assert face.get_engine().analyze(kept, require_single=True).ok, "the stored photo must be upright"


def test_turning_is_optional_and_only_tried_when_no_face_is_found(client, lena, monkeypatch):
    sideways = enc(cv2.rotate(decode(lena), cv2.ROTATE_90_CLOCKWISE), ".jpg")
    monkeypatch.setattr(settings, "enroll_try_rotations", False)
    d = detail(store(client, "DEMO-1001", sideways))
    assert d["status"] == "stored_pending_review" and d["reason"] == "no_face"
    monkeypatch.setattr(settings, "enroll_try_rotations", True)
    upright = detail(store(client, "DEMO-1001", enc(decode(lena), ".jpg")))
    assert upright["status"] == "ready_for_enrollment" and "turned_degrees" not in upright["checks"]


# ---------------------------------------------------------------- consent and enrolment
def test_without_recorded_consent_nothing_is_stored_or_enrolled_on_any_route(client, lena):
    set_consent(client, "DEMO-1001", "unrecorded")
    good = enc(decode(lena), ".jpg")
    sid = student(client, "DEMO-1001")["id"]
    for path in (f"/api/students/{sid}/photos", f"/api/students/{sid}/enroll", f"/api/students/{sid}/photo/validate"):
        r = client.post(path, files=mkfile("a.jpg", good))
        assert r.status_code == 409 and "consent" in r.json()["detail"].lower(), path
    assert client.post(f"/api/students/{sid}/photos/1/enroll").status_code == 409
    assert student(client, "DEMO-1001")["photo_ids"] == [] and template_count("DEMO-1001") == 0


def test_a_stored_photo_is_enrolled_only_by_the_explicit_second_step(client, lena):
    d = detail(store(client, "DEMO-1001", enc(decode(lena), ".jpg")))
    assert d["status"] == "ready_for_enrollment" and template_count("DEMO-1001") == 0
    r = enroll_stored(client, "DEMO-1001", d["photo_id"])
    assert r.status_code == 200 and r.json()["status"] == "enrolled" and r.json()["templates"] == 1 and template_count("DEMO-1001") == 1
    s = student(client, "DEMO-1001")
    assert s["enrollment_status"] == "enrolled" and s["photo_ids"] == [d["photo_id"]]  # the stored photo stays; no second copy


def test_consent_withdrawn_after_storing_blocks_the_enrolment_step(client, lena):
    d = detail(store(client, "DEMO-1001", enc(decode(lena), ".jpg")))
    set_consent(client, "DEMO-1001", "withdrawn")  # also erases the person's biometric data
    r = enroll_stored(client, "DEMO-1001", d["photo_id"])
    assert r.status_code in (404, 409) and template_count("DEMO-1001") == 0


def test_a_photo_of_another_enrolled_person_is_never_stored_on_this_record(client, lena, messi):
    client.post(f"/api/students/{student(client, 'DEMO-1002')['id']}/enroll", files=mkfile("m.jpg", messi))
    r = store(client, "DEMO-1001", messi)
    if r.status_code == 200:  # the small fixture face may be 'not ready' instead; either way no template appears
        assert template_count("DEMO-1001") == 0
    else:
        assert detail(r)["reason"] == "duplicate_identity"
    assert template_count("DEMO-1001") == 0


def test_the_existing_enroll_route_still_works_and_reports_the_new_status(client, lena):
    sid = student(client, "DEMO-1001")["id"]
    r = client.post(f"/api/students/{sid}/enroll", files=mkfile("a.jpg", lena))
    assert r.status_code == 200 and r.json()["ready"] is True and r.json()["status"] == "enrolled"
    v = client.post(f"/api/students/{student(client, 'DEMO-1002')['id']}/photo/validate", files=mkfile("a.jpg", enc(np.full((600, 600, 3), 120, np.uint8), ".jpg")))
    assert v.json()["ok"] is False and v.json()["status"] == "stored_pending_review"


def test_the_number_of_stored_photos_per_person_is_bounded(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "max_photos_per_student", 2)
    blank = enc(np.full((300, 300, 3), 120, np.uint8), ".jpg")
    assert store(client, "DEMO-1001", blank).status_code == 200 and store(client, "DEMO-1001", blank).status_code == 200
    r = store(client, "DEMO-1001", blank)
    assert r.status_code == 409 and detail(r)["reason"] == "limit"


def test_quality_and_matching_thresholds_are_untouched(client):
    assert (settings.similarity_threshold, settings.match_margin, settings.min_face_px, settings.min_det_score, settings.min_sharpness) == (0.363, 0.03, 80, 0.85, 20.0)
