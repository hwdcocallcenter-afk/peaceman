"""Somali-first alert wording (built from stored data, never hard-coded) and genuine camera snapshot evidence."""
import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import crypto
from app import db as dbm
from app import service
from app.config import settings
from app.main import app
from conftest import img
from test_tenant_isolation import client_b, tenants  # noqa: F401


def cam(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), 1)


def live(c, code, data, source="live"):
    return c.post("/api/recognize", data={"camera_id": cam(c, code)["id"], "input_source": source}, files=img("f.jpg", data)).json()


def enroll(c, code, data):
    r = c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img("a.jpg", data))
    assert r.status_code == 200, r.text


def edit(c, code, **fields):
    s = student(c, code)
    r = c.put(f"/api/students/{s['id']}", json={"student_code": s["student_code"], "full_name": s["full_name"],
                                                "branch_id": s["branch"]["id"], **fields})
    assert r.status_code == 200, r.text


def rename(c, code, full_name):
    s = student(c, code)
    assert c.put(f"/api/students/{s['id']}", json={"student_code": s["student_code"], "full_name": full_name, "branch_id": s["branch"]["id"]}).status_code == 200


def alert_of(c, res):
    return next(a for a in c.get("/api/alerts").json() if a["id"] == res["alert_id"])


def review(c, res, action, notes="Sabab qoran"):
    r = c.post(f"/api/alerts/{res['alert_id']}/review", json={"action": action, "notes": notes})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- Somali wording
def test_pending_candidate_message_is_built_from_the_registry_name_camera_and_configured_district(client, lena):
    rename(client, "DEMO-1001", "Xaawo Nuur")                      # a name that appears nowhere in the code
    client.put(f"/api/cameras/{cam(client, 'CAM-01')['id']}", json={"district": "Daynile"})
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "online"})
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-05", lena)  # the camera numbered 5, district Heliwaa
    m = alert_of(client, res)["event"]["message"]
    assert m["so"]["headline"] == "Xaawo Nuur ayaa ka muuqday Kaamirada 5 (Local Webcam (Demo)) ee degmada Heliwaa. Fadlan xaqiiji aqoonsiga qofka."
    assert m["so"]["status"] == "Qofkan waxaa loo malaynayaa magaca Xaawo Nuur. Fadlan xaqiiji aqoonsiga."
    assert m["en"]["headline"] == "Xaawo Nuur was seen on Camera 5 (Local Webcam (Demo)) in Heliwaa district. Please verify the person's identity."
    assert alert_of(client, res)["event"]["match_status"]["so"] == "sugaya xaqiijin" and m["state"] == "pending"
    assert m["default_language"] == "so" and client.get("/api/config").json()["display_language"] == "so"
    # change the data and the words follow: nothing is hard-coded
    rename(client, "DEMO-1001", "Cabdi Warsame")
    client.put(f"/api/cameras/{cam(client, 'CAM-04')['id']}", json={"district": "Karaan"})
    res2 = live(client, "CAM-04", lena)
    assert alert_of(client, res2)["event"]["message"]["so"]["headline"].startswith("Cabdi Warsame ayaa ka muuqday Kaamirada 4 (Sports Field) ee degmada Karaan.")


def test_a_camera_without_a_configured_district_is_described_by_its_site_not_an_invented_place(client, lena):
    client.put(f"/api/cameras/{cam(client, 'CAM-01')['id']}", json={"district": ""})
    enroll(client, "DEMO-1001", lena)
    m = alert_of(client, live(client, "CAM-01", lena))["event"]["message"]
    assert m["so"]["headline"].startswith("Ava Thornton ayaa ka muuqday Kaamirada 1 (Main Gate), goobta Riverside Campus.")
    assert "degmada lama qeexin" in m["so"]["location"] and "district not set" in m["en"]["location"]


def test_confirmed_and_rejected_wording_and_status_words(client, lena):
    enroll(client, "DEMO-1001", lena)
    a = live(client, "CAM-01", lena)
    review(client, a, "confirm", "Waan xaqiijiyey meesha")
    e = alert_of(client, a)["event"]
    assert e["message"]["so"]["headline"] == "Aqoonsiga Ava Thornton waa la xaqiijiyey." and e["match_status"]["so"] == "la xaqiijiyey"
    assert e["message"]["en"]["headline"] == "The identity of Ava Thornton has been confirmed."
    for action, tag in (("false_positive", "b"), ("dismiss", "c")):
        res = live(client, "CAM-04" if tag == "b" else "CAM-02", lena)
        review(client, res, action, "Qof kale")
        ev = alert_of(client, res)["event"]
        assert ev["message"]["so"]["headline"] == "Aqoonsigii waa la diiday; qofka lama xaqiijin." and ev["match_status"]["so"] == "la diiday"
        assert "Ava" not in ev["message"]["so"]["headline"]  # a rejected match no longer presents the name as the identity


def test_acknowledging_or_escalating_does_not_make_a_match_look_confirmed(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-01", lena)
    for action in ("acknowledge", "reviewed"):
        review(client, res, action, "")
        e = alert_of(client, res)["event"]
        assert e["match_status"]["code"] == "pending" and "Fadlan xaqiiji" in e["message"]["so"]["headline"]


def test_cross_site_candidate_is_pending_and_shows_registered_and_camera_locations_separately(client, lena):
    enroll(client, "DEMO-1001", lena)
    edit(client, "DEMO-1001", registered_district="Waberi")
    res = live(client, "CAM-02", lena)  # registered at Riverside; seen at Hillcrest
    a = alert_of(client, res)
    so = a["event"]["message"]["so"]
    assert a["status"] == "pending" and a["event"]["match_status"]["code"] == "pending"
    assert so["registered"] == "Goobta diiwaanka qofka: Riverside Campus, degmada Waberi."
    assert so["location"] == "Goobta kaamirada: Kaamirada 2 (East Corridor), degmada Cabdicasiis, goobta Hillcrest Campus."
    assert "sugayaa xaqiijin" in so["cross_site"] and "Riverside Campus" in so["cross_site"] and "Hillcrest Campus" in so["cross_site"]
    assert "Ma aha aqoonsi la xaqiijiyey" in so["cross_site"]
    en = a["event"]["message"]["en"]
    assert "pending review" in en["cross_site"] and "not a confirmed identity" in en["cross_site"]
    assert en["registered"] == "Person's registered location: Riverside Campus, district Waberi."
    # a same-site sighting carries no cross-site sentence
    same = alert_of(client, live(client, "CAM-01", lena))["event"]["message"]["so"]
    assert "cross_site" not in same


def test_unknown_face_message_is_neutral_and_never_names_or_accuses(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "unknown_face_alerts", True)
    res = live(client, "CAM-02", lena)  # nobody enrolled
    m = alert_of(client, res)["event"]["message"]
    assert m["so"]["headline"] == "Weji aan la aqoonsan ayaa ka muuqday kaamirada 2 (East Corridor) ee degmada Cabdicasiis."
    assert m["en"]["headline"] == "An unidentified face appeared on Camera 2 (East Corridor) in Cabdicasiis district."
    assert alert_of(client, res)["event"]["match_status"]["so"] == "lama aqoonsan"
    text = (m["so"]["headline"] + m["en"]["headline"]).lower()
    assert not any(w in text for w in ("tuhm", "shaki", "suspicious", "criminal", "danger", "ava"))
    assert alert_of(client, res)["event"]["student"] is None and m["state"] == "unknown"


def test_message_time_is_mogadishu_time_from_the_stored_utc_instant(client, lena):
    from datetime import datetime
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-01", lena)
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, res["event"]["id"]).ts = datetime(2026, 10, 25, 6, 30, 15)
        s.commit()
    a = alert_of(client, res)
    assert a["event"]["ts"] == "2026-10-25T06:30:15Z"
    assert a["event"]["message"]["so"]["time"] == "Waqtiga (Africa/Mogadishu): 2026-10-25 09:30:15"
    assert a["event"]["message"]["en"]["time"] == "Time (Africa/Mogadishu): 2026-10-25 09:30:15"
    assert a["event"]["message"]["time_local"] == "2026-10-25 09:30:15" and a["event"]["message"]["timezone"] == "Africa/Mogadishu"


def test_camera_failure_message_and_history_rows_carry_the_wording(client, lena):
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "online"})
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "offline"})
    tech = next(e for e in client.get("/api/events?outcome=technical&limit=5").json() if e["camera"]["code"] == "CAM-05")
    assert tech["message"]["so"]["headline"] == "Kaamirada 5 (Local Webcam (Demo)) waa go'day ama lama xiriiri karo."
    assert tech["evidence_info"]["expected"] is False and tech["evidence_info"]["label"] is None  # a failed camera has no snapshot to miss
    enroll(client, "DEMO-1001", lena)
    live(client, "CAM-01", lena)
    item = client.get("/api/person-history").json()["items"][0]
    assert item["message"]["so"]["headline"].startswith("Ava Thornton ayaa ka muuqday Kaamirada 1")


# ---------------------------------------------------------------- snapshot evidence
@pytest.fixture
def snaps(monkeypatch):
    monkeypatch.setattr(settings, "evidence_enabled", True)


def stored_frame(c, event_id):
    r = c.get(f"/api/events/{event_id}/evidence")
    assert r.status_code == 200
    return decode(r.content)


def test_live_camera_event_keeps_the_real_frame_with_capture_time_and_camera_metadata(client, lena, snaps):
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "online"})  # a real, running source
    enroll(client, "DEMO-1001", lena)
    frame = lena  # the frame the camera delivered: 512x512
    res = live(client, "CAM-05", frame)
    info = alert_of(client, res)["event"]["evidence_info"]
    assert info["available"] is True and info["source"] == "live" and info["camera_id"] == cam(client, "CAM-05")["id"]
    assert info["camera_code"] == "CAM-05" and info["camera_district"] == "Heliwaa" and info["captured_at"].endswith("Z")
    assert info["label"]["so"] == "Sawir dhab ah oo laga qabtay kaamirada (LIVE)"
    shot = stored_frame(client, res["event"]["id"])
    assert shot.shape[:2] == (512, 512) and np.abs(shot.astype(int) - decode(frame).astype(int)).mean() < 12  # the camera frame itself
    photo_id = student(client, "DEMO-1001")["photo_ids"][0]
    photo = decode(client.get(f"/api/students/{student(client, 'DEMO-1001')['id']}/photos/{photo_id}").content)
    assert photo.shape[:2] == (480, 480) and photo.shape != shot.shape  # the registry photo is a different image, never used as evidence
    r = client.get(f"/api/events/{res['event']['id']}/evidence")
    assert r.headers["x-evidence-source"] == "live" and r.headers["x-evidence-camera"] == "CAM-05" and r.headers["cache-control"] == "no-store"


def test_demo_footage_and_manual_images_are_labelled_as_what_they_are(client, lena, snaps):
    enroll(client, "DEMO-1001", lena)
    demo = alert_of(client, live(client, "CAM-01", lena))["event"]["evidence_info"]
    assert demo["source"] == "demo" and "VIDEO DEMO" in demo["label"]["so"] and "ma aha kaamiro dhab ah" in demo["label"]["so"]
    assert "not a real camera" in demo["label"]["en"]
    manual = live(client, "CAM-04", lena, source="lab-test")["event"]["evidence_info"]
    assert manual["source"] == "manual" and "ma aha sawir kaamiro" in manual["label"]["so"]  # never passed off as camera evidence


def test_when_no_frame_is_kept_the_event_says_sawir_lama_helin_and_why(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    monkeypatch.setattr(settings, "evidence_enabled", False)
    off = live(client, "CAM-01", lena)["event"]
    assert off["has_evidence"] is False and off["evidence_info"]["available"] is False
    assert off["evidence_info"]["label"]["so"] == "Sawir lama helin" and off["evidence_info"]["reason_code"] == "disabled"
    assert off["evidence_info"]["reason"]["so"] == "kaydinka sawirada dhacdooyinka waa la damiyey"
    assert client.get(f"/api/events/{off['id']}/evidence").status_code == 404  # nothing is invented
    monkeypatch.setattr(settings, "evidence_enabled", True)
    monkeypatch.setattr(service.cv2, "imencode", lambda *a, **k: (False, None))  # the frame cannot be encoded
    failed = live(client, "CAM-02", lena)
    assert failed["alert_id"] and failed["event"]["has_evidence"] is False  # the alert still exists, honestly without a picture
    assert failed["event"]["evidence_info"]["reason_code"] == "capture_failed" and failed["event"]["evidence_info"]["label"]["so"] == "Sawir lama helin"


def test_unidentified_faces_are_not_photographed_unless_an_admin_enables_it(client, lena, snaps, monkeypatch):
    res = live(client, "CAM-01", lena)  # nobody enrolled
    info = res["event"]["evidence_info"]
    assert res["event"]["has_evidence"] is False and info["reason_code"] == "unknown_face" and info["label"]["so"] == "Sawir lama helin"
    assert "ilaalinta khaaska" in info["reason"]["so"]
    monkeypatch.setattr(settings, "evidence_unknown_faces", True)
    service.reset_tracks()
    again = live(client, "CAM-02", lena)
    assert again["event"]["student"] is None and again["event"]["has_evidence"] is True and again.get("alert_id") is None


def test_only_the_event_snapshot_is_stored_not_every_frame(client, lena, snaps, monkeypatch):
    t = {"now": 1000.0}
    monkeypatch.setattr(service, "_clock", lambda: t["now"])
    enroll(client, "DEMO-1001", lena)
    for _ in range(6):  # the same person stays in view across six frames
        live(client, "CAM-01", lena)
        t["now"] += 2
    with dbm.session_factory(system=True) as s:
        mine = s.query(dbm.Event).filter(dbm.Event.student_id == student(client, "DEMO-1001")["id"], dbm.Event.input_source == "live").all()
        assert len(mine) == 1 and sum(e.evidence is not None for e in mine) == 1


def test_snapshot_is_encrypted_at_rest_and_linked_to_its_event_and_camera(client, lena, snaps):
    import sqlite3
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-02", lena)
    with sqlite3.connect(settings.database_path) as con:
        blob, at, src, camera_id = con.execute("select evidence, evidence_at, evidence_source, camera_id from events where id=?", (res["event"]["id"],)).fetchone()
    plain = crypto.decrypt(blob)  # not a search for "JFIF": those letters can occur by chance in base64 text
    assert blob.startswith(b"gAAAA") and plain[:2] == b"\xff\xd8" and plain[:64] not in blob
    assert at and src == "demo" and camera_id == cam(client, "CAM-02")["id"]


# ---------------------------------------------------------------- access, audit, retention, tenants
def test_evidence_needs_login_is_audited_and_can_be_downloaded(client, lena, snaps):
    enroll(client, "DEMO-1001", lena)
    eid = live(client, "CAM-01", lena)["event"]["id"]
    with TestClient(app) as anon:
        assert anon.get(f"/api/events/{eid}/evidence").status_code == 401
        assert anon.get(f"/api/events/{eid}/evidence?download=true").status_code == 401
    view = client.get(f"/api/events/{eid}/evidence")
    dl = client.get(f"/api/events/{eid}/evidence", params={"download": "true"})
    assert view.status_code == 200 and "content-disposition" not in view.headers
    assert dl.headers["content-disposition"] == f'attachment; filename="evidence-event-{eid}-CAM-01.jpg"' and dl.content == view.content
    with TestClient(app) as rv:  # reviewers verify matches, so they may view the snapshot
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert rv.get(f"/api/events/{eid}/evidence").status_code == 200
    rows = [a for a in client.get("/api/audit?limit=300").json() if a["action"] == f"GET /api/events/{eid}/evidence"]
    assert len(rows) >= 3 and {r["actor"] for r in rows} >= {"admin", "rev"}  # admin view + download, reviewer view


def test_another_organization_can_not_see_or_download_this_ones_snapshots(client, client_b, tenants, lena, snaps):  # noqa: F811
    enroll(client, "DEMO-1001", lena)
    mine = live(client, "CAM-01", lena)["event"]["id"]
    with dbm.session_factory(system=True) as s:  # give tenant B an event snapshot of its own
        ev = s.get(dbm.Event, tenants["event"])
        ev.evidence, ev.evidence_source = crypto.encrypt(cv2.imencode(".jpg", np.full((50, 50, 3), 90, np.uint8))[1].tobytes()), "live"
        s.commit()
    assert client.get(f"/api/events/{tenants['event']}/evidence").status_code == 404
    assert client.get(f"/api/events/{tenants['event']}/evidence?download=true").status_code == 404
    assert client_b.get(f"/api/events/{mine}/evidence").status_code == 404
    assert client_b.get(f"/api/events/{tenants['event']}/evidence").status_code == 200
    assert all(e["id"] != tenants["event"] for e in client.get("/api/events?limit=500").json())


def test_retention_removes_old_events_and_their_snapshots(client, lena, snaps):
    from datetime import timedelta
    enroll(client, "DEMO-1001", lena)
    eid = live(client, "CAM-01", lena)["event"]["id"]
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, eid).ts = dbm.utcnow() - timedelta(days=settings.retention_days + 3)
        s.commit()
    client.post("/api/admin/retention-run")
    assert client.get(f"/api/events/{eid}/evidence").status_code == 404


def test_camera_wall_recent_events_carry_message_and_snapshot_or_missing_reason(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    monkeypatch.setattr(settings, "evidence_enabled", True)
    a = live(client, "CAM-01", lena)
    import time as _t
    service.reset_tracks()
    monkeypatch.setattr(settings, "evidence_enabled", False)
    b = live(client, "CAM-01", lena)
    review(client, b, "false_positive", "Qof kale")
    rows = client.get("/api/events", params={"camera_id": cam(client, "CAM-01")["id"], "limit": 3}).json()
    assert [r["id"] for r in rows][:2] == [b["event"]["id"], a["event"]["id"]]  # latest first
    assert rows[0]["evidence_info"]["label"]["so"] == "Sawir lama helin" and rows[0]["match_status"]["so"] == "la diiday"
    assert rows[1]["evidence_info"]["available"] is True and rows[1]["match_status"]["so"] == "sugaya xaqiijin"
    assert cam(client, "CAM-01")["last_event"]["message"]["so"]["headline"] == "Aqoonsigii waa la diiday; qofka lama xaqiijin."
    assert _t  # keep import used
