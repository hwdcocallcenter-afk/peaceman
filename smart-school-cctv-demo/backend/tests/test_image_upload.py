"""Upload/storage validity is separate from face-recognition eligibility: any safely decodable JPEG/PNG/WebP is accepted;
only photos that pass every recognition check create a template. Consent and the 0.363 threshold are unchanged."""
import cv2
import numpy as np
import pytest

from app.config import settings
from conftest import img


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def enc(arr, ext, *params):
    return cv2.imencode(ext, arr, list(params))[1].tobytes()


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), 1)


def post(c, code, data, name="a.jpg"):
    return c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img(name, data))


def test_threshold_unchanged():
    assert settings.similarity_threshold == 0.363


@pytest.mark.parametrize("ext,params", [(".jpg", ()), (".png", ()), (".webp", (cv2.IMWRITE_WEBP_QUALITY, 95))])
def test_each_supported_format_enrolls_with_valid_consent(client, lena, ext, params):
    r = post(client, "DEMO-1001", enc(decode(lena), ext, *params), "photo" + ext)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ready"] is True and body["templates"] == 1 and body["student"]["registration"] == "Enrolled"
    assert body["student"]["photo_ids"]  # encrypted JPEG copy stored (WebP/PNG converted)


@pytest.mark.parametrize("ext,params", [(".png", ()), (".webp", (cv2.IMWRITE_WEBP_QUALITY, 90))])
def test_validate_dry_run_accepts_png_and_webp(client, lena, ext, params):
    s = student(client, "DEMO-1001")
    r = client.post(f"/api/students/{s['id']}/photo/validate", files=img("p" + ext, enc(decode(lena), ext, *params)))
    assert r.status_code == 200 and r.json()["ok"] is True


def test_webp_header_dims_parsed(lena):
    from app import face
    a = decode(lena)
    for q in (95, 50):
        assert face.image_dims(enc(a, ".webp", cv2.IMWRITE_WEBP_QUALITY, q)) == (512, 512)


def test_oversized_file_gets_clear_413_for_enroll_and_validate(client):
    big = b"\xff\xd8\xff" + b"\x00" * (20 * 1024 * 1024 + 10)
    r = post(client, "DEMO-1001", big)
    assert r.status_code == 413 and "20 MB" in r.json()["detail"]
    s = student(client, "DEMO-1001")
    assert client.post(f"/api/students/{s['id']}/photo/validate", files=img("a.jpg", big)).status_code == 413
    assert student(client, "DEMO-1001")["photo_ids"] == []


@pytest.mark.parametrize("data,reason", [
    (b"GIF89a" + b"\x00" * 300, "bad_format"),
    (b"%PDF-1.4 not an image", "bad_format"),
    (b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 50, "bad_format"),
    (b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 40, "corrupt_image"),
    (b"\xff\xd8\xff" + b"junk" * 50, "corrupt_image"),
    (b"", "empty_file"),
])
def test_invalid_files_are_rejected_and_nothing_is_stored(client, data, reason):
    r = post(client, "DEMO-1001", data)
    assert r.status_code in (415, 422) and r.json()["detail"]["reason"] == reason
    s = student(client, "DEMO-1001")
    assert s["photo_ids"] == [] and s["templates"] == 0


def test_truncated_webp_with_valid_header_is_not_stored(client, lena):
    good = enc(decode(lena), ".webp", cv2.IMWRITE_WEBP_QUALITY, 90)
    r = post(client, "DEMO-1001", good[:len(good) // 3])
    assert r.status_code == 422 and r.json()["detail"]["reason"] == "corrupt_image"
    s = student(client, "DEMO-1001")
    assert s["templates"] == 0 and s["photo_ids"] == []


def _not_ready(client, data, reason, name="a.png"):
    r = post(client, "DEMO-1001", data, name)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is True and b["ready"] is False and b["stored"] is True and b["reason"] == reason
    assert "NOT ready for recognition" in b["message"]
    s = b["student"]
    assert s["templates"] == 0 and len(s["photo_ids"]) == 1 and "not ready" in s["registration"]
    return s


def test_no_face_image_is_stored_but_not_ready(client):
    _not_ready(client, enc(np.full((400, 400, 3), 120, np.uint8), ".png"), "no_face")


def test_multiple_faces_image_is_stored_but_not_ready(client, lena):
    a = decode(lena)
    _not_ready(client, enc(np.hstack([a, a]), ".png"), "multiple_faces")


def test_dark_image_is_stored_but_not_ready(client, lena):
    dark = (decode(lena) * 0.12).astype(np.uint8)
    b = post(client, "DEMO-1001", enc(dark, ".png")).json()
    assert b["ok"] is True and b["ready"] is False and b["stored"] is True and b["student"]["templates"] == 0


def test_blurry_image_is_stored_but_not_ready(client, lena):
    blur = cv2.GaussianBlur(decode(lena), (0, 0), 14)
    b = post(client, "DEMO-1001", enc(blur, ".webp", cv2.IMWRITE_WEBP_QUALITY, 90)).json()
    assert b["ok"] is True and b["ready"] is False and b["student"]["templates"] == 0
    assert b["reason"] in ("too_blurry", "no_face", "low_detection_score", "face_too_small")


def test_tiny_image_is_stored_but_not_ready(client, lena):
    _not_ready(client, enc(cv2.resize(decode(lena), (100, 100)), ".png"), "image_too_small")


def test_not_ready_photo_never_recognizes_and_a_good_photo_can_follow(client, lena):
    _not_ready(client, enc(np.full((400, 400, 3), 120, np.uint8), ".png"), "no_face")
    cam = next(c for c in client.get("/api/cameras").json() if c["code"] == "CAM-01")
    res = client.post("/api/recognize", data={"camera_id": cam["id"]}, files=img("f.jpg", lena)).json()
    assert res["event"]["student"] is None  # no template, so no identity
    ok = post(client, "DEMO-1001", lena).json()
    assert ok["ready"] is True and ok["student"]["templates"] == 1 and ok["student"]["registration"] == "Enrolled"


def test_without_consent_nothing_is_stored_even_for_valid_images(client, lena):
    created = client.post("/api/students", json={"student_code": "NEW-9", "full_name": "N", "branch_id": 1}).json()
    for data in (lena, enc(np.full((400, 400, 3), 120, np.uint8), ".png")):
        r = client.post(f"/api/students/{created['id']}/enroll", files=img("a.jpg", data))
        assert r.status_code == 409 and "consent" in r.json()["detail"].lower()
    s = next(x for x in client.get("/api/students").json() if x["id"] == created["id"])
    assert s["templates"] == 0 and s["photo_ids"] == []


def test_duplicate_identity_still_blocks(client, lena):
    assert post(client, "DEMO-1001", lena).status_code == 200
    r = post(client, "DEMO-2001", lena)
    assert r.status_code == 422 and r.json()["detail"]["reason"] == "duplicate_identity"
    assert student(client, "DEMO-2001")["photo_ids"] == []


def test_validate_flags_not_ready_photos_as_storable(client):
    s = student(client, "DEMO-1001")
    r = client.post(f"/api/students/{s['id']}/photo/validate", files=img("a.png", enc(np.full((400, 400, 3), 120, np.uint8), ".png"))).json()
    assert r["ok"] is False and r["reason"] == "no_face" and r["storable"] is True
    r = client.post(f"/api/students/{s['id']}/photo/validate", files=img("a.gif", b"GIF89a" + b"\x00" * 300)).json()
    assert r["ok"] is False and r["reason"] == "bad_format" and r["storable"] is False
