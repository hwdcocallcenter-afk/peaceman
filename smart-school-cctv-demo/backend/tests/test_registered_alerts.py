"""Registered-person real-time recognition alerts: upload, consent, tracking/dedupe, history, audit, roles."""
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import hub, service
from app.config import settings
from app.main import app
from conftest import img

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def camera(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def recognize(c, cam, data, **kw):
    return c.post("/api/recognize", data={"camera_id": cam["id"], **kw}, files=img("f.jpg", data)).json()


def enroll_raw(c, code, data, name="a.jpg"):
    return c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img(name, data))


def enroll(c, code, data):
    r = enroll_raw(c, code, data)
    assert r.status_code == 200, r.text


def encode(im, ext=".jpg"):
    return cv2.imencode(ext, im)[1].tobytes()


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), 1)


# ---- 1. photo upload to the registry
def test_png_and_jpg_uploads_enroll(client, lena):
    assert enroll_raw(client, "DEMO-1001", lena, "a.jpg").status_code == 200
    png = encode(decode(lena), ".png")
    r = enroll_raw(client, "DEMO-2001", png, "c.png")
    # same face as DEMO-1001 -> rejected as duplicate identity, which proves PNG decoded and matched
    assert r.status_code == 422 and r.json()["detail"]["reason"] == "duplicate_identity"


def test_png_accepted_when_face_is_new(client, lena, messi, relaxed_gates):
    big = cv2.resize(decode(messi), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    r = enroll_raw(client, "DEMO-1002", encode(big, ".png"), "m.png")
    assert r.status_code == 200 and r.json()["templates"] == 1


@pytest.mark.parametrize("payload,name", [
    (b"GIF89a" + b"\x00" * 200, "x.gif"), (b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 100, "x.webp"),
    (b"%PDF-1.4 hello", "x.jpg"), (b"just text", "x.png"), (b"BM" + b"\x00" * 100, "x.bmp")])
def test_non_jpeg_png_rejected_even_if_named_jpg(client, payload, name):
    r = enroll_raw(client, "DEMO-1001", payload, name)
    assert r.status_code == 415 and r.json()["detail"]["reason"] == "bad_format" and "JPG" in r.json()["detail"]["message"]
    assert student(client, "DEMO-1001")["templates"] == 0


def test_upload_quality_and_single_face_validation(client, lena):
    a = decode(lena)
    cases = {
        "no_face": encode(np.full((480, 640, 3), 120, np.uint8)),
        "face_too_small": encode(cv2.resize(a, (250, 250))),
        "multiple_faces": encode(np.hstack([a, a])),
    }
    for reason, data in cases.items():
        r = enroll_raw(client, "DEMO-1001", data)
        # valid images are accepted and stored, but flagged not ready for recognition (no template is created)
        assert r.status_code == 200 and r.json()["ready"] is False and r.json()["reason"] == reason, (reason, r.text)
    blurry = encode(cv2.GaussianBlur(a, (0, 0), 25))
    r = enroll_raw(client, "DEMO-1001", blurry)
    assert r.status_code == 200 and r.json()["ready"] is False and r.json()["reason"] in ("too_blurry", "no_face", "low_detection_score")
    dark = encode((a * 0.08).astype(np.uint8))
    r = enroll_raw(client, "DEMO-1001", dark)
    assert r.status_code == 200 and r.json()["ready"] is False
    assert student(client, "DEMO-1001")["templates"] == 0  # no template for any unsuitable photo


# ---- consent
def test_enrollment_and_matching_require_granted_consent(client, lena):
    created = client.post("/api/students", json={"student_code": "NEW-1", "full_name": "Test", "branch_id": 1}).json()
    assert created["consent_status"] == "unrecorded" and created["monitoring"] == "Consent required"
    r = client.post(f"/api/students/{created['id']}/enroll", files=img("a.jpg", lena))
    assert r.status_code == 409 and "consent" in r.json()["detail"].lower()
    put = lambda **k: client.put(f"/api/students/{created['id']}", json={"student_code": "NEW-1", "full_name": "Test", "branch_id": 1, **k}).json()
    g = put(consent_status="granted")
    assert g["consent_status"] == "granted" and g["consent_recorded_by"] == "admin" and g["consent_recorded_at"]
    assert client.post(f"/api/students/{created['id']}/enroll", files=img("a.jpg", lena)).status_code == 200
    ok = recognize(client, camera(client, "CAM-01"), lena)  # NEW-1 is registered at Riverside = CAM-01's site
    assert ok["outcome"] == "normal" and ok["event"]["student"]["student_code"] == "NEW-1"
    w = put(consent_status="withdrawn")
    assert w["monitoring"] == "Consent withdrawn" and w["templates"] == 0 and w["photo_ids"] == []  # biometrics erased


def test_person_without_consent_is_not_matched(client, lena):
    enroll(client, "DEMO-1001", lena)
    s = student(client, "DEMO-1001")
    client.put(f"/api/students/{s['id']}", json={"student_code": s["student_code"], "full_name": s["full_name"],
                                                 "branch_id": s["branch"]["id"], "consent_status": "unrecorded"})
    assert student(client, "DEMO-1001")["monitoring"] == "Consent required"
    res = recognize(client, camera(client, "CAM-01"), lena)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None


# ---- 2/3/4. recognised registered person -> real-time alert even with no rule
def test_registered_person_raises_realtime_alert_without_any_rule(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "evidence_enabled", True)
    enroll(client, "DEMO-1001", lena)
    got = []
    unsub = hub.subscribe(got.append, 1)
    try:
        res = recognize(client, camera(client, "CAM-01"), lena)
    finally:
        unsub()
    assert res["outcome"] == "normal" and res["alert_id"]
    push = next(m for m in got if m["type"] == "event")
    e = push["event"]
    assert push["alert_id"] == res["alert_id"]
    assert e["student"]["student_code"] == "DEMO-1001" and e["student"]["full_name"] == "Ava Thornton"
    assert e["camera"]["code"] == "CAM-01" and e["observed_branch"]["name"] == "Riverside Campus"
    assert e["ts"] and e["similarity"] > settings.similarity_threshold and e["rule_name"] is None and e["has_evidence"]
    alert = client.get("/api/alerts?status=pending").json()
    mine = next(a for a in alert if a["id"] == res["alert_id"])
    assert mine["kind"] == "recognition" and mine["event"]["student"]["student_code"] == "DEMO-1001"
    assert client.get(f"/api/events/{e['id']}/evidence").content[:2] == b"\xff\xd8"
    assert "embedding" not in str(got).lower()


def test_no_evidence_when_disabled(client, lena):
    enroll(client, "DEMO-1001", lena)
    e = recognize(client, camera(client, "CAM-01"), lena)["event"]
    assert e["has_evidence"] is False


def test_unknown_face_never_gets_an_identity(client, lena, messi, relaxed_gates):
    enroll(client, "DEMO-1001", lena)
    big = encode(cv2.resize(decode(messi), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
    res = recognize(client, camera(client, "CAM-01"), big)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None
    assert res["event"]["registered_branch"] is None and res["event"]["similarity"] is None
    assert res["alert_id"] is None and res["event"]["has_evidence"] is False  # no face-match alert for an unknown face


# ---- 6. tracking-based deduplication and reappearance
@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1000.0}
    monkeypatch.setattr(service, "_clock", lambda: t["now"])
    return t


def test_same_visit_suppressed_reappearance_alerts_again(client, lena, clock, monkeypatch):
    monkeypatch.setattr(settings, "cooldown_seconds", 600)  # long cooldown must not hide a return
    enroll(client, "DEMO-1001", lena)
    cam = camera(client, "CAM-01")
    first = recognize(client, cam, lena)
    assert first["outcome"] == "normal" and not first["deduplicated"]
    for dt in (3, 6, 9, 12, 15):  # keeps being seen, never absent for >= 10 s
        clock["now"] += 3
        again = recognize(client, cam, lena)
        assert again["deduplicated"] and again["event"]["id"] == first["event"]["id"], dt
    clock["now"] += 25  # left the view for 25 s
    back = recognize(client, cam, lena)
    assert not back["deduplicated"] and back["event"]["id"] != first["event"]["id"] and back["alert_id"]
    n = [e for e in client.get("/api/events?limit=500").json() if e["input_source"] == "lab-test" and e["student"]]
    assert len(n) == 2


def test_dedupe_is_per_camera_and_per_person(client, lena, messi, clock, relaxed_gates):
    enroll(client, "DEMO-1001", lena)
    a, b = camera(client, "CAM-01"), camera(client, "CAM-04")  # both Riverside
    e1, e2 = recognize(client, a, lena), recognize(client, b, lena)
    assert not e1["deduplicated"] and not e2["deduplicated"] and e1["event"]["id"] != e2["event"]["id"]
    assert recognize(client, a, lena)["deduplicated"]


def test_unknown_faces_tracked_individually(client, lena, messi, clock, relaxed_gates):
    big = encode(cv2.resize(decode(messi), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
    cam = camera(client, "CAM-01")
    u1 = recognize(client, cam, lena)             # nobody enrolled: both faces are unknown
    assert u1["outcome"] == "unrecognized" and not u1["deduplicated"]
    assert recognize(client, cam, lena)["deduplicated"]            # same unknown person still in view
    other = recognize(client, cam, big)                            # a different unknown person
    assert other["outcome"] == "unrecognized" and not other["deduplicated"]
    assert other["event"]["id"] != u1["event"]["id"]


def test_site_change_is_a_new_event_even_in_same_visit(client, lena, clock):
    enroll(client, "DEMO-1001", lena)
    cam = camera(client, "CAM-01")
    assert recognize(client, cam, lena)["outcome"] == "normal"
    hill = next(b["id"] for b in client.get("/api/branches").json() if b["name"] == "Hillcrest Campus")
    client.put(f"/api/cameras/{cam['id']}", json={"branch_id": hill})
    res = recognize(client, camera(client, "CAM-01"), lena)
    assert res["outcome"] == "cross_branch" and not res["deduplicated"]


# ---- synthetic footage: reappearance, camera status labels, failure
def make_clip(path: Path, face_img, face_s=1, blank_s=2, fps=10):
    h, w = face_img.shape[:2]
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (w, h))
    for _ in range(face_s * fps):
        vw.write(face_img)
    for _ in range(blank_s * fps):
        vw.write(np.full((h, w, 3), 90, np.uint8))
    vw.release()


def wait_for(fn, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.4)


@pytest.fixture
def live_client(client, monkeypatch):
    from app import live
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    monkeypatch.setattr(settings, "process_fps", 5)
    monkeypatch.setattr(settings, "presence_gap_seconds", 1.0)
    yield client
    live.manager.stop_all()


def test_synthetic_footage_person_leaves_and_returns(live_client, lena):
    c = live_client
    enroll(c, "DEMO-1001", lena)
    settings.demo_media_dir.mkdir(parents=True, exist_ok=True)
    make_clip(settings.demo_media_dir / "visit.avi", decode(lena))
    cam = camera(c, "CAM-04")
    got = []
    unsub = hub.subscribe(got.append, 1)
    try:
        r = c.put(f"/api/cameras/{cam['id']}", json={"source_type": "video_file", "source_url": "visit.avi"})
        assert r.json()["display_status"] in ("OFFLINE", "VIDEO DEMO")

        def normals():
            return [e for e in c.get("/api/events?limit=100").json()
                    if e["camera"]["code"] == "CAM-04" and e["outcome"] == "normal" and e["input_source"] == "live"]

        assert wait_for(lambda: len(normals()) >= 2), "expected a new alert when the person reappears"
    finally:
        unsub()
    ev = sorted(normals(), key=lambda e: e["ts"])
    assert ev[1]["ts"] > ev[0]["ts"] and all(e["student"]["student_code"] == "DEMO-1001" for e in ev)
    # ~5 face frames per visit were analysed but only one event per visit was created
    assert len(ev) <= 4
    pushed = [m for m in got if m["type"] == "event" and m["event"]["outcome"] == "normal"]
    assert len(pushed) >= 2 and all(m["alert_id"] for m in pushed)
    assert camera(c, "CAM-04")["display_status"] == "VIDEO DEMO"  # prerecorded footage is never "LIVE"


def test_camera_status_labels_never_call_demo_footage_live(client):
    cams = {c["code"]: c for c in client.get("/api/cameras").json()}
    for code in ("CAM-01", "CAM-02", "CAM-03", "CAM-04"):
        assert cams[code]["display_status"] == "VIDEO DEMO" and cams[code]["is_live"] is False
        assert "simulated" in cams[code]["label"].lower()
    assert cams["CAM-05"]["display_status"] == "OFFLINE"  # webcam not started
    cid = cams["CAM-05"]["id"]
    assert client.put(f"/api/cameras/{cid}", json={"status": "online"}).json()["display_status"] == "LIVE"
    assert client.put(f"/api/cameras/{cid}", json={"status": "offline"}).json()["display_status"] == "OFFLINE"
    dash = client.get("/api/dashboard").json()["camera_status"]
    assert dash == {"VIDEO DEMO": 4, "OFFLINE": 1}


def test_camera_failure_is_offline_technical_never_an_identity(live_client, lena):
    c = live_client
    enroll(c, "DEMO-1001", lena)
    settings.demo_media_dir.mkdir(parents=True, exist_ok=True)
    (settings.demo_media_dir / "broken.avi").write_bytes(b"corrupt")
    cam = camera(c, "CAM-04")
    c.put(f"/api/cameras/{cam['id']}", json={"source_type": "video_file", "source_url": "broken.avi"})
    ev = wait_for(lambda: next((e for e in c.get("/api/events").json()
                                if e["camera"]["code"] == "CAM-04" and e["outcome"] == "technical"), None))
    assert ev and ev["student"] is None and ev["similarity"] is None
    assert camera(c, "CAM-04")["display_status"] == "OFFLINE"
    assert c.get("/api/alerts?status=pending").json()  # seeded alerts only; no fabricated identity alert
    assert all(a["event"]["camera"]["code"] != "CAM-04" for a in c.get("/api/alerts").json())


# ---- 8. history search, alert handling, audit
def seed_history(c, lena, clock):
    enroll(c, "DEMO-1001", lena)
    recognize(c, camera(c, "CAM-01"), lena)                      # recognised at home
    clock["now"] += 100
    recognize(c, camera(c, "CAM-02"), lena)                      # cross-site
    clock["now"] += 100
    recognize(c, camera(c, "CAM-03"), np.full((300, 300, 3), 5, np.uint8).tobytes())  # technical (undecodable)


def test_searchable_history(client, lena, clock):
    seed_history(client, lena, clock)
    get = lambda **p: client.get("/api/events", params={"limit": 100, **p}).json()
    by_id = get(q="DEMO-1001")
    assert by_id and all(e["student"]["student_code"] == "DEMO-1001" for e in by_id)
    assert {e["outcome"] for e in by_id} == {"normal", "cross_branch"}
    assert get(q="ava thornton") == by_id or len(get(q="ava thornton")) == len(by_id)
    assert all(e["outcome"] == "cross_branch" for e in get(outcome="cross_branch"))
    assert all(e["camera"]["code"] == "CAM-02" for e in get(q="CAM-02"))
    live = [e for e in get(q="DEMO-1001") if e["input_source"] != "sample"]  # seeded sample rows have no alert
    assert len(live) == 2 and all(e["alert"] and e["alert"]["status"] == "pending" for e in live)
    assert get(date_from="2999-01-01") == []
    page1, page2 = get(limit=2), get(limit=2, offset=2)
    assert len(page1) == 2 and {e["id"] for e in page1}.isdisjoint({e["id"] for e in page2})
    aid = client.get("/api/alerts?status=pending").json()[0]["id"]
    client.post(f"/api/alerts/{aid}/review", json={"action": "false_positive", "notes": "Different person"})
    fp = get(alert_status="false_positive")
    assert len(fp) == 1 and fp[0]["alert"]["id"] == aid


def test_false_positive_and_review_audit(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, camera(client, "CAM-01"), lena)
    aid = res["alert_id"]
    assert client.post(f"/api/alerts/{aid}/review", json={"action": "false_positive", "notes": ""}).status_code == 422
    out = client.post(f"/api/alerts/{aid}/review", json={"action": "false_positive", "notes": "Sibling, not the registered person"}).json()
    assert out["status"] == "false_positive" and out["reviewer"] == "admin"
    log = client.get("/api/audit?limit=200").json()
    actions = [r["action"] for r in log]
    assert f"alert {aid} -> false_positive" in actions
    assert any(a.startswith("POST /api/students/") and a.endswith("/enroll") for a in actions)
    assert "login" in actions
    assert "Sibling" not in str(log) and "embedding" not in str(log).lower()  # notes/biometrics never in the audit


def test_audit_records_failed_logins_and_sensitive_reads_and_requires_admin(client, lena):
    with TestClient(app) as other:
        assert other.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    enroll(client, "DEMO-1001", lena)
    s = student(client, "DEMO-1001")
    client.get(f"/api/students/{s['id']}/photos/{s['photo_ids'][0]}")
    client.delete(f"/api/students/{s['id']}/templates")
    actions = [r["action"] for r in client.get("/api/audit?limit=200").json()]
    assert "login failed" in actions
    assert f"GET /api/students/{s['id']}/photos/{s['photo_ids'][0]}" in actions
    assert f"DELETE /api/students/{s['id']}/templates" in actions


# ---- 9. role-based access
def test_reviewer_role_is_limited(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, camera(client, "CAM-01"), lena)
    s = student(client, "DEMO-1001")
    with TestClient(app) as rv:
        r = rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert r.status_code == 200 and r.json()["role"] == "reviewer"
        assert rv.get("/api/auth/me").json()["role"] == "reviewer"
        # may view and review
        assert rv.get("/api/alerts").status_code == 200 and rv.get("/api/events").status_code == 200
        assert rv.get("/api/dashboard").status_code == 200 and rv.get("/api/cameras").status_code == 200
        ok = rv.post(f"/api/alerts/{res['alert_id']}/review", json={"action": "acknowledge"})
        assert ok.status_code == 200 and ok.json()["reviewer"] == "rev"
        # may not manage the registry, biometrics, cameras, rules, data, audit or reference photos
        denied = [rv.post("/api/students", json={"student_code": "X-1", "full_name": "x", "branch_id": 1}),
                  rv.put(f"/api/students/{s['id']}", json={"student_code": "DEMO-1001", "full_name": "x", "branch_id": 1}),
                  rv.delete(f"/api/students/{s['id']}"), rv.delete(f"/api/students/{s['id']}/templates"),
                  rv.delete("/api/biometrics"), rv.post("/api/admin/purge-events"),
                  rv.post(f"/api/students/{s['id']}/enroll", files=img("a.jpg", lena)),
                  rv.put("/api/cameras/1", json={"branch_id": 2}), rv.get("/api/audit"),
                  rv.get(f"/api/students/{s['id']}/photos/{s['photo_ids'][0]}"),
                  rv.post("/api/recognize", data={"camera_id": 1}, files=img("a.jpg", lena)),
                  rv.post(f"/api/students/{s['id']}/rules", json={"name": "r", "kind": "cross_site"})]
        assert [d.status_code for d in denied] == [403] * len(denied)
    with TestClient(app) as anon:
        assert anon.get("/api/alerts").status_code == 401
        assert anon.get("/api/config").status_code == 401


def test_reviewer_login_disabled_without_password(client, monkeypatch):
    monkeypatch.setattr(settings, "reviewer_password", "")
    with TestClient(app) as rv:
        assert rv.post("/api/auth/login", json={"username": "rev", "password": ""}).status_code == 401




