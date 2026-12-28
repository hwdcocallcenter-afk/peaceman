"""Live, person-focused monitoring: registry, encryption, rules, automatic recognition, push delivery."""
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from sqlalchemy import text

from app import crypto, hub
from app import db as dbm
from app.config import settings
from conftest import img

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def camera(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def recognize(c, cam, data, **kw):
    return c.post("/api/recognize", data={"camera_id": cam["id"], **kw}, files=img("f.jpg", data)).json()


def enroll(c, code, data):
    r = c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img("a.jpg", data))
    assert r.status_code == 200, r.text
    return student(c, code)


def update(c, code, **fields):
    s = student(c, code)
    body = {"student_code": s["student_code"], "full_name": s["full_name"], "branch_id": s["branch"]["id"], **fields}
    r = c.put(f"/api/students/{s['id']}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def branch_id(c, name):
    return next(b["id"] for b in c.get("/api/branches").json() if b["name"] == name)


def raw_one(sql, **params):
    """First row of a raw query straight from the database (SQLite or Postgres), bypassing the API."""
    with dbm.session_factory(system=True) as s:
        return tuple(s.execute(text(sql), params).fetchone())


# ---- encryption at rest
def test_templates_photos_and_urls_encrypted_with_separate_key(client, lena):
    enroll(client, "DEMO-1001", lena)
    (blob,) = raw_one("select embedding from face_templates")
    (photo,) = raw_one("select image from reference_photos")
    blob, photo = bytes(blob), bytes(photo)
    assert len(blob) != 512 and blob.startswith(b"gAAAA")      # Fernet token, not raw float32[128]
    assert photo.startswith(b"gAAAA")
    plain = crypto.decrypt(photo)
    assert plain[:2] == b"\xff\xd8" and plain[:64] not in photo  # not the picture itself ("JFIF" can occur by chance in base64 text)
    assert settings.key_file.exists() and settings.key_file != settings.database_path
    if not settings.database_url:  # SQLite only: the key must not appear anywhere in the database file
        assert settings.key_file.read_bytes() not in settings.database_path.read_bytes()
    assert client.get("/api/students").json()  # no endpoint exposes templates
    assert "embedding" not in client.get("/api/students").text


def test_legacy_plaintext_templates_are_migrated(client, lena):
    from app import face, service
    enroll(client, "DEMO-1001", lena)
    with dbm.session_factory(system=True) as s:
        t = s.query(dbm.FaceTemplate).first()
        t.embedding = face.to_bytes(service.load_vec(t.embedding))  # simulate a V1 plaintext row
        s.commit()
        assert len(t.embedding) == 512
        assert service.migrate_templates(s) == 1
        assert len(s.query(dbm.FaceTemplate).first().embedding) != 512
    assert recognize(client, camera(client, "CAM-01"), lena)["outcome"] == "normal"  # still matches


def test_reference_photo_served_only_to_admin(client, lena):
    s = enroll(client, "DEMO-1001", lena)
    pid = s["photo_ids"][0]
    r = client.get(f"/api/students/{s['id']}/photos/{pid}")
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"
    client.cookies.clear()
    assert client.get(f"/api/students/{s['id']}/photos/{pid}").status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "pw-test"})
    client.delete(f"/api/students/{s['id']}/templates")
    assert student(client, "DEMO-1001")["photo_ids"] == []


# ---- registry authorisation
@pytest.mark.parametrize("fields,state", [
    ({"expires_at": "2000-01-01"}, "Expired"),
    ({"valid_from": "2999-01-01"}, "Not yet valid"),
    ({"review_status": "pending"}, "Review pending"),
    ({"review_status": "rejected"}, "Rejected"),
])
def test_unauthorised_records_are_not_matched(client, lena, fields, state):
    enroll(client, "DEMO-1001", lena)
    assert update(client, "DEMO-1001", **fields)["monitoring"] == state
    res = recognize(client, camera(client, "CAM-01"), lena)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None


def test_disabled_record_not_matched(client, lena):
    s = enroll(client, "DEMO-1001", lena)
    client.post(f"/api/students/{s['id']}/status", json={"status": "inactive"})
    assert student(client, "DEMO-1001")["monitoring"] == "Disabled"
    assert recognize(client, camera(client, "CAM-01"), lena)["outcome"] == "unrecognized"


def test_applicable_sites_limit_where_a_person_is_matched(client, lena):
    enroll(client, "DEMO-1001", lena)
    update(client, "DEMO-1001", applicable_branch_ids=[branch_id(client, "Riverside Campus")])
    assert recognize(client, camera(client, "CAM-01"), lena)["outcome"] == "normal"
    assert recognize(client, camera(client, "CAM-02"), lena)["outcome"] == "cross_branch"  # any site of the organisation: a warning for review, not silent


def test_registry_fields_roundtrip_and_validation(client):
    s = update(client, "DEMO-1001", monitoring_reason="Consented demo participant", authorization_ref="AUTH-7",
               expires_at="2999-12-31")
    assert s["monitoring_reason"] == "Consented demo participant" and s["expires_at"] == "2999-12-31"
    assert client.put(f"/api/students/{s['id']}", json={"student_code": "DEMO-1001", "full_name": "x", "branch_id": 1,
                                                        "expires_at": "garbage"}).status_code == 422


def test_expired_registry_biometrics_purged(client, lena, monkeypatch):
    s = enroll(client, "DEMO-1001", lena)
    update(client, "DEMO-1001", expires_at="2000-01-01")
    monkeypatch.setattr(settings, "registry_expired_purge_days", 30)
    assert client.post("/api/admin/retention-run").json()["expired_registry_cleared"] == 1
    assert student(client, "DEMO-1001")["templates"] == 0 and s["id"]


# ---- person-specific rules
def rule(c, code, **kw):
    body = {"name": "Rule", "kind": "cross_site", "priority": "normal", **kw}
    r = c.post(f"/api/students/{student(c, code)['id']}/rules", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_cross_site_rule_priority_name_and_exceptions(client, lena):
    enroll(client, "DEMO-1001", lena)  # registered at Riverside
    hill, lake = branch_id(client, "Hillcrest Campus"), branch_id(client, "Lakeview Campus")
    rule(client, "DEMO-1001", name="Cross-site visit", priority="high", exempt_branch_ids=[lake])
    hit = recognize(client, camera(client, "CAM-02"), lena)  # Hillcrest
    assert hit["outcome"] == "cross_branch" and hit["alert_id"]
    assert hit["event"]["rule_name"] == "Cross-site visit" and hit["event"]["priority"] == "high"
    client.put(f"/api/cameras/{camera(client, 'CAM-03')['id']}", json={"branch_id": lake})
    exempt = recognize(client, camera(client, "CAM-03"), lena)  # Lakeview is an exception
    assert exempt["outcome"] == "normal" and exempt["alert_id"]  # still a recognition alert, but not a rule alert
    assert exempt["event"]["rule_name"] is None
    assert hill  # silence lint


def test_person_with_only_a_disabled_or_expired_rule_raises_no_alert(client, lena):
    enroll(client, "DEMO-1001", lena)
    rule(client, "DEMO-1001", enabled=False)
    rule(client, "DEMO-1001", expires_at="2000-01-01")
    res = recognize(client, camera(client, "CAM-02"), lena)
    assert res["outcome"] == "normal" and res["event"]["rule_name"] is None  # recognition only, no rule alert


def test_watch_site_rule_alerts_even_at_registered_site_and_camera_scope(client, lena):
    enroll(client, "DEMO-1001", lena)
    cam1 = camera(client, "CAM-01")
    r = rule(client, "DEMO-1001", name="Gate watch", kind="watch_site", camera_id=cam1["id"], priority="high")
    hit = recognize(client, cam1, lena)
    assert hit["outcome"] == "rule_match" and hit["event"]["priority"] == "high" and hit["alert_id"]
    # same site, other camera -> rule scoped to CAM-01 does not apply
    cam4 = camera(client, "CAM-04")
    assert recognize(client, cam4, lena)["outcome"] == "normal"
    assert client.delete(f"/api/rules/{r['id']}").status_code == 200
    assert student(client, "DEMO-1001")["rules"] == []


def test_default_cross_site_when_no_rules(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, camera(client, "CAM-02"), lena)
    assert res["outcome"] == "cross_branch" and res["event"]["rule_name"] == "Default cross-site check"


# ---- multiple faces
def test_multiple_faces_each_handled_unknown_stays_unknown(client, lena, messi, relaxed_gates):
    enroll(client, "DEMO-1001", lena)
    a = cv2.imdecode(np.frombuffer(lena, np.uint8), 1)
    b = cv2.imdecode(np.frombuffer(messi, np.uint8), 1)
    b = cv2.resize(b, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    h = max(a.shape[0], b.shape[0])
    pad = lambda x: cv2.copyMakeBorder(x, 0, h - x.shape[0], 0, 0, cv2.BORDER_CONSTANT)
    both = cv2.imencode(".jpg", np.hstack([pad(a), pad(b)]))[1].tobytes()
    res = recognize(client, camera(client, "CAM-01"), both)
    outcomes = sorted(f["outcome"] for f in res["faces"])
    assert outcomes == ["normal", "unrecognized"] and res["faces_detected"] >= 2
    unknown = next(f for f in res["faces"] if f["outcome"] == "unrecognized")
    assert unknown["student_code"] is None


# ---- alert workflow
def test_alert_acknowledge_resolve_and_notes_required(client):
    a = client.get("/api/alerts?status=pending").json()[0]
    ack = client.post(f"/api/alerts/{a['id']}/review", json={"action": "acknowledge"}).json()
    assert ack["status"] == "acknowledged" and ack["reviewer"] == "admin"
    for act in ("confirm", "escalate", "resolve"):
        assert client.post(f"/api/alerts/{a['id']}/review", json={"action": act, "notes": " "}).status_code == 422
    ok = client.post(f"/api/alerts/{a['id']}/review", json={"action": "resolve", "notes": "Parent pickup verified"}).json()
    assert ok["status"] == "resolved" and ok["notes"] == "Parent pickup verified"


# ---- persistence, dedupe, push
def test_alert_persists_in_database(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, camera(client, "CAM-02"), lena)
    row = raw_one("select a.status, e.outcome, e.similarity from alerts a join events e on e.id=a.event_id "
                  "where a.id=:aid", aid=res["alert_id"])
    assert row[0] == "pending" and row[1] == "cross_branch" and row[2] > settings.similarity_threshold


def test_hub_receives_new_events_not_duplicates_and_no_biometrics(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "cooldown_seconds", 60)
    enroll(client, "DEMO-1001", lena)
    got = []
    unsub = hub.subscribe(got.append, 1)
    try:
        cam = camera(client, "CAM-02")
        recognize(client, cam, lena)
        recognize(client, cam, lena)  # inside cooldown: must not be pushed again
        r = client.put(f"/api/cameras/{cam['id']}", json={"branch_id": 1})
        assert r.status_code == 200
    finally:
        unsub()
    events = [m for m in got if m["type"] == "event"]
    assert len(events) == 1 and events[0]["event"]["outcome"] == "cross_branch" and events[0]["alert_id"]
    assert any(m["type"] == "camera" for m in got)
    flat = str(got).lower()
    assert "embedding" not in flat and "image" not in flat


def test_sse_endpoint_requires_auth(client):
    client.cookies.clear()
    assert client.get("/api/stream/events").status_code == 401


# ---- evidence frames
def test_evidence_off_by_default_and_encrypted_when_enabled(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    first = recognize(client, camera(client, "CAM-01"), lena)
    assert first["event"]["has_evidence"] is False
    assert client.get(f"/api/events/{first['event']['id']}/evidence").status_code == 404
    monkeypatch.setattr(settings, "evidence_enabled", True)
    second = recognize(client, camera(client, "CAM-02"), lena)
    eid = second["event"]["id"]
    assert second["event"]["has_evidence"] is True
    assert client.get(f"/api/events/{eid}/evidence").content[:2] == b"\xff\xd8"
    (raw,) = raw_one("select evidence from events where id=:eid", eid=eid)
    assert bytes(raw).startswith(b"gAAAA")
    client.cookies.clear()
    assert client.get(f"/api/events/{eid}/evidence").status_code == 401


# ---- automatic recognition from a server-side video source (no button press)
def wait_for(fn, timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.4)
    return None


@pytest.fixture
def live_client(client, monkeypatch):
    from app import live
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    monkeypatch.setattr(settings, "process_fps", 5)
    yield client
    live.manager.stop_all()


def test_video_demo_camera_recognises_automatically_and_cross_site(live_client, lena):
    from make_demo_video import make
    c = live_client
    enroll(c, "DEMO-1001", lena)
    (settings.demo_media_dir).mkdir(parents=True, exist_ok=True)
    (settings.demo_media_dir / "p.jpg").write_bytes(lena)
    make(settings.demo_media_dir / "p.jpg", settings.demo_media_dir / "face.avi", seconds=2)
    cam = camera(c, "CAM-04")  # Riverside, registered site of DEMO-1001
    r = c.put(f"/api/cameras/{cam['id']}", json={"source_type": "video_file", "source_url": "face.avi"})
    assert r.status_code == 200 and r.json()["label"].startswith("VIDEO DEMO") and r.json()["is_live"] is False

    def events():
        return [e for e in c.get("/api/events").json() if e["camera"]["code"] == "CAM-04" and e["input_source"] == "live"]

    normal = wait_for(lambda: next((e for e in events() if e["outcome"] == "normal"), None))
    assert normal and normal["student"]["student_code"] == "DEMO-1001"  # no /api/recognize call was made
    assert camera(c, "CAM-04")["status"] == "demo"
    from app import live
    assert wait_for(lambda: live.manager.latest(cam["id"]))[:2] == b"\xff\xd8"  # tile frames come from the worker

    c.put(f"/api/cameras/{cam['id']}", json={"branch_id": branch_id(c, "Hillcrest Campus")})
    cross = wait_for(lambda: next((e for e in events() if e["outcome"] == "cross_branch"), None))
    assert cross and cross["registered_branch"]["name"] == "Riverside Campus"
    assert any(a["event"]["id"] == cross["id"] for a in c.get("/api/alerts?status=pending").json())


def test_unreachable_source_marks_camera_offline_with_technical_event(live_client):
    c = live_client
    cam = camera(c, "CAM-04")
    settings.demo_media_dir.mkdir(parents=True, exist_ok=True)
    (settings.demo_media_dir / "bad.avi").write_bytes(b"not a video")
    c.put(f"/api/cameras/{cam['id']}", json={"source_type": "video_file", "source_url": "bad.avi"})
    ev = wait_for(lambda: next((e for e in c.get("/api/events").json()
                                if e["camera"]["code"] == "CAM-04" and e["outcome"] == "technical"), None))
    assert ev and ev["student"] is None and ev["similarity"] is None
    assert camera(c, "CAM-04")["status"] == "offline"


def test_camera_source_validation(client):
    cam = camera(client, "CAM-04")
    put = lambda **b: client.put(f"/api/cameras/{cam['id']}", json=b)
    assert put(source_type="ip", source_url="ftp://x").status_code == 422
    assert put(source_type="ip", source_url="").status_code == 422
    assert put(source_type="video_file", source_url="../../etc/passwd").status_code == 422
    ok = put(source_type="ip", source_url="rtsp://user:secret@10.0.0.5:554/stream1")
    assert ok.status_code == 200 and ok.json()["source_host"] == "10.0.0.5:554" and ok.json()["is_live"] is True
    assert "secret" not in ok.text and "secret" not in client.get("/api/cameras").text
    (enc,) = raw_one("select source_url_enc from cameras where code='CAM-04'")
    assert "secret" not in enc and "rtsp" not in enc


def test_webcam_stop_records_disconnection_technical_event(client):
    cam = camera(client, "CAM-05")
    assert client.put(f"/api/cameras/{cam['id']}", json={"status": "online"}).json()["status"] == "online"
    got = []
    unsub = hub.subscribe(got.append, 1)
    try:
        client.put(f"/api/cameras/{cam['id']}", json={"status": "offline"})
    finally:
        unsub()
    ev = [m for m in got if m["type"] == "event"]
    assert len(ev) == 1 and ev[0]["event"]["outcome"] == "technical" and ev[0]["event"]["student"] is None

