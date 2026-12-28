"""Identity vs location in alerts, repeat sightings, multi-frame tracking, and unknown/unauthorised faces."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import cv2
import numpy as np
import pytest

from app import db as dbm
from app import face, notify, service
from app.config import settings
from conftest import img

MAPPING = {  # code: (name, district, site)
    "CAM-01": ("Main Gate", "Hodan", "Riverside Campus"),
    "CAM-02": ("East Corridor", "Cabdicasiis", "Hillcrest Campus"),
    "CAM-03": ("Library Entrance", "Wadajir", "Lakeview Campus"),
    "CAM-04": ("Sports Field", "Yaaqshiid", "Riverside Campus"),
    "CAM-05": ("Local Webcam (Demo)", "Heliwaa", "Riverside Campus"),
}


def cam(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), 1)


def big(b):
    return cv2.imencode(".jpg", cv2.resize(decode(b), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))[1].tobytes()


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


def alerts(c, **p):
    return c.get("/api/alerts", params=p).json()


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1000.0}
    monkeypatch.setattr(service, "_clock", lambda: t["now"])
    return t


# ---------------------------------------------------------------- 1. camera, district, site
def test_every_camera_has_the_configured_name_district_and_site_everywhere(client, lena):
    enroll(client, "DEMO-1001", lena)
    for code, (name, district, site) in MAPPING.items():
        c = cam(client, code)
        assert (c["name"], c["district"], c["branch"]["name"]) == (name, district, site)
        assert next(h for h in client.get("/api/cameras/health").json() if h["code"] == code)["district"] == district
    for code in ("CAM-01", "CAM-02", "CAM-03", "CAM-04"):
        res = live(client, code, lena)
        e = next(a for a in alerts(client) if a["id"] == res["alert_id"])["event"]
        assert (e["camera"]["code"], e["camera"]["name"], e["camera"]["district"], e["observed_branch"]["name"]) == (code, *MAPPING[code][:2], MAPPING[code][2])
    hist = client.get("/api/person-history").json()["items"]
    assert {(i["camera"]["code"], i["camera"]["district"], i["site"]["name"]) for i in hist} == {(k, v[1], v[2]) for k, v in MAPPING.items() if k != "CAM-05"}


def test_an_administrator_can_correct_a_district_and_every_view_follows(client, lena):
    enroll(client, "DEMO-1001", lena)
    assert client.put(f"/api/cameras/{cam(client, 'CAM-03')['id']}", json={"district": "Karaan"}).status_code == 200
    res = live(client, "CAM-03", lena)
    assert next(a for a in alerts(client) if a["id"] == res["alert_id"])["event"]["camera"]["district"] == "Karaan"
    assert client.get("/api/person-history").json()["items"][0]["camera"]["district"] == "Karaan"
    assert any(a["action"] == "camera CAM-03 district label changed" for a in client.get("/api/audit?limit=100").json())


# ---------------------------------------------------------------- 2. identity versus location, Mogadishu time
def test_alert_separates_registered_person_from_camera_location_and_uses_mogadishu_time(client, lena):
    enroll(client, "DEMO-1001", lena)
    edit(client, "DEMO-1001", registered_district="Hodan")
    res = live(client, "CAM-02", lena)  # registered at Riverside, seen at Hillcrest by the Cabdicasiis camera
    a = next(x for x in alerts(client) if x["id"] == res["alert_id"])
    e = a["event"]
    assert (e["student"]["full_name"], e["student"]["student_code"], e["student"]["registered_district"]) == ("Ava Thornton", "DEMO-1001", "Hodan")
    assert e["registered_branch"]["name"] == "Riverside Campus"                      # registered location
    assert (e["camera"]["code"], e["camera"]["name"], e["camera"]["district"]) == ("CAM-02", "East Corridor", "Cabdicasiis")
    assert e["observed_branch"]["name"] == "Hillcrest Campus"                        # where it was seen: a different thing
    assert e["similarity"] > settings.similarity_threshold and e["ts"].endswith("Z")
    assert client.get("/api/config").json()["timezone"] == "Africa/Mogadishu"        # configured display zone
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, e["id"]).ts = datetime(2026, 10, 25, 6, 30, 15)
        s.commit()
    stored = next(x for x in alerts(client) if x["id"] == a["id"])["event"]["ts"]
    assert stored == "2026-10-25T06:30:15Z"                                          # data untouched: still UTC
    local = datetime.fromisoformat(stored[:-1]).replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Africa/Mogadishu"))
    assert local.strftime("%Y-%m-%d %H:%M:%S %z") == "2026-10-25 09:30:15 +0300"     # what the UI shows (EAT, UTC+3)


def test_cross_site_match_stays_pending_human_review_until_a_person_confirms(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-03", lena)
    a = next(x for x in alerts(client) if x["id"] == res["alert_id"])
    assert res["outcome"] == "cross_branch" and a["status"] == "pending" and a["kind"] == "cross_branch" and a["reviewer"] is None
    item = client.get("/api/person-history").json()["items"][0]
    assert item["verification"] == "provisional" and item["verified_by"] is None
    assert client.post(f"/api/alerts/{a['id']}/review", json={"action": "confirm", "notes": ""}).status_code == 422  # needs a reason
    assert client.post(f"/api/alerts/{a['id']}/review", json={"action": "acknowledge"}).status_code == 200
    assert client.get("/api/person-history").json()["items"][0]["verification"] == "provisional"  # acknowledged is not confirmed
    ok = client.post(f"/api/alerts/{a['id']}/review", json={"action": "confirm", "notes": "Checked with the duty officer"}).json()
    assert ok["status"] == "confirmed" and ok["reviewer"] == "admin"
    assert client.get("/api/person-history").json()["items"][0]["verification"] == "confirmed"


# ---------------------------------------------------------------- 3. repeat sightings and cooldown
def test_no_spam_while_visible_new_auditable_sighting_after_leaving_and_earlier_alerts_do_not_block(client, lena, clock, monkeypatch):
    monkeypatch.setattr(settings, "presence_gap_seconds", 30)  # configurable absence needed to reset the visit
    monkeypatch.setattr(settings, "cooldown_seconds", 600)     # a long cooldown must not hide a genuine return
    monkeypatch.setattr(settings, "evidence_enabled", True)
    enroll(client, "DEMO-1001", lena)
    first = live(client, "CAM-01", lena)
    assert not first["deduplicated"] and first["alert_id"]
    for _ in range(5):                                         # continuously visible: frames 20 s apart, under the 30 s gap
        clock["now"] += 20
        assert live(client, "CAM-01", lena)["deduplicated"]
    assert len(client.get("/api/person-history").json()["items"]) == 1
    client.post(f"/api/alerts/{first['alert_id']}/review", json={"action": "confirm", "notes": "Verified on site"})  # earlier alert reviewed
    clock["now"] += 31                                         # left the view for longer than the configured gap
    second = live(client, "CAM-01", lena)
    assert not second["deduplicated"] and second["event"]["id"] != first["event"]["id"] and second["alert_id"]
    clock["now"] += 31
    third = live(client, "CAM-01", lena)
    assert third["event"]["id"] not in (first["event"]["id"], second["event"]["id"])
    items = client.get("/api/person-history").json()["items"]
    assert [i["event_id"] for i in items] == [first["event"]["id"], second["event"]["id"], third["event"]["id"]]
    assert [i["verification"] for i in items] == ["confirmed", "provisional", "provisional"]  # new sightings await their own review
    assert all(i["evidence"]["available"] for i in items)       # evidence kept per sighting, behind admin-only history
    for i in items:
        assert client.get(i["evidence"]["url"]).content[:2] == b"\xff\xd8"


def test_absence_shorter_than_the_configured_interval_is_not_a_new_visit(client, lena, clock, monkeypatch):
    monkeypatch.setattr(settings, "presence_gap_seconds", 60)
    enroll(client, "DEMO-1001", lena)
    first = live(client, "CAM-01", lena)
    clock["now"] += 45
    assert live(client, "CAM-01", lena)["deduplicated"]
    clock["now"] += 61
    assert live(client, "CAM-01", lena)["event"]["id"] != first["event"]["id"]


# ---------------------------------------------------------------- 4. multi-frame tracking
@pytest.fixture
def two_frames(monkeypatch):
    monkeypatch.setattr(settings, "match_confirm_frames", 2)


def test_a_match_needs_consecutive_frames_before_anyone_is_named_or_alerted(client, lena, clock, two_frames):
    enroll(client, "DEMO-1001", lena)
    n_events = len(client.get("/api/events?limit=500").json())
    r1 = live(client, "CAM-01", lena)
    assert r1["outcome"] == "pending" and r1["pending"] is True and r1["event"] is None and r1.get("alert_id") is None
    assert r1["tracking"] == {"frames_matched": 1, "frames_needed": 2, "certain": False}
    assert "Ava" not in str(r1) and "DEMO-1001" not in str(r1) and "No identity is claimed" in r1["message"]
    assert len(client.get("/api/events?limit=500").json()) == n_events and client.get("/api/person-history").json()["items"] == []
    clock["now"] += 1
    r2 = live(client, "CAM-01", lena)
    assert r2["outcome"] == "normal" and r2["event"]["student"]["full_name"] == "Ava Thornton" and r2["alert_id"]
    clock["now"] += 1
    assert live(client, "CAM-01", lena)["deduplicated"]  # and the visit continues without more alerts


def test_evidence_is_kept_per_face_and_never_moves_between_different_people(client, lena, messi, clock, two_frames, relaxed_gates):
    # Changed with face tracking: a DIFFERENT face seen between two frames of A no longer wipes A's evidence (it is a
    # different person, with its own track); and B's frame never counts towards A, nor A's towards B.
    enroll(client, "DEMO-1001", lena)
    enroll(client, "DEMO-2001", big(messi))
    steps = []
    for data in (lena, big(messi), lena):  # A, B, A
        steps.append(live(client, "CAM-02", data))
        clock["now"] += 1
    assert [s["outcome"] for s in steps[:2]] == ["pending", "pending"]
    assert steps[1]["tracking"]["frames_matched"] == 1  # B: only its own frame
    assert steps[1]["tracks"][0]["track"] != steps[0]["tracks"][0]["track"]  # two people, two tracks
    assert steps[2]["outcome"] in ("normal", "cross_branch") and steps[2]["event"]["student"]["student_code"] == "DEMO-1001"
    assert steps[2]["tracks"][0]["track"] == steps[0]["tracks"][0]["track"]  # A's own two frames confirmed A
    assert steps[2]["tracks"][0]["status"] == "matched" and steps[2]["tracks"][0]["student_code"] == "DEMO-1001"
    assert live(client, "CAM-02", big(messi))["event"]["student"]["student_code"] == "DEMO-2001"  # B needed its own 2nd frame


def test_a_gap_restarts_the_count_and_manual_single_photos_are_not_delayed(client, lena, clock, two_frames):
    enroll(client, "DEMO-1001", lena)
    assert live(client, "CAM-01", lena)["outcome"] == "pending"
    clock["now"] += 40  # longer than the presence gap: the earlier frame no longer counts
    assert live(client, "CAM-01", lena)["tracking"]["frames_matched"] == 1
    manual = live(client, "CAM-04", lena, source="lab-test")  # the Manual Test page sends one photo
    assert manual["outcome"] == "normal" and manual["event"]["input_source"] == "lab-test"


def test_unknown_faces_are_never_pending_matches_and_weak_associations_are_not_claimed(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "match_confirm_frames", 2)
    res = live(client, "CAM-01", lena)  # nobody enrolled
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res.get("alert_id") is None
    # an unidentified face that only weakly resembles an earlier one is recorded separately, with that stated
    f = face.get_engine().analyze(decode(lena)).feature
    rng = np.random.default_rng(1)
    u = rng.normal(size=f.shape).astype(np.float32)
    u -= u.dot(f) * f
    u /= np.linalg.norm(u)
    weak = (0.42 * f + np.sqrt(1 - 0.42**2) * u).astype(np.float32)
    service.reset_tracks()
    c1 = cam(client, "CAM-02")
    with dbm.session_factory(system=True) as s:
        camera = s.get(dbm.Camera, c1["id"])
        service._tracks.append({"cam": camera.id, "branch": camera.branch_id, "sid": None, "outcome": "unrecognized",
                                "vec": weak, "last": service._clock(), "event_id": 0})
        assert service._unknown_assoc_uncertain(camera, f) is True
        strong = (0.8 * f + np.sqrt(1 - 0.64) * u).astype(np.float32)
        service._tracks[-1]["vec"] = strong
        assert service._unknown_assoc_uncertain(camera, f) is False  # clearly the same face: no doubt to report
        service._tracks[-1]["vec"] = (0.1 * f + np.sqrt(1 - 0.01) * u).astype(np.float32)
        assert service._unknown_assoc_uncertain(camera, f) is False  # clearly a different face
        service._tracks[-1]["vec"] = weak
    res2 = live(client, "CAM-02", lena)
    assert res2["event"]["student"] is None and "could not be reliably associated" in res2["event"]["detail"]
    assert res2.get("alert_id") is None


# ---------------------------------------------------------------- 5. unknown and unauthorised faces
def test_an_unknown_face_never_gets_a_name_an_alert_or_a_notification(client, lena, messi, relaxed_gates, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "run_inline", True)
    monkeypatch.setattr(settings, "sms_provider", "twilio")
    monkeypatch.setattr(settings, "twilio_account_sid", "ACtest")
    monkeypatch.setattr(settings, "twilio_auth_token", "t")
    monkeypatch.setattr(settings, "twilio_from", "+15550000000")
    monkeypatch.setattr(notify, "transport", lambda url, form, u, p: sent.append(form) or 201)
    client.post("/api/notifications/recipients", json={"name": "Duty", "phone": "+15551234567"})
    enroll(client, "DEMO-1001", lena)
    for _ in range(3):
        res = live(client, "CAM-01", big(messi))
        assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res["event"]["registered_branch"] is None
        assert res.get("alert_id") is None and res["event"]["similarity"] is None
    assert sent == [] and client.get("/api/person-history").json()["items"] == []
    assert all(a["event"]["student"] is not None or a["event"]["input_source"] == "sample" for a in alerts(client))  # no unknown-face alerts


@pytest.mark.parametrize("fields", [
    {"review_status": "pending"}, {"review_status": "rejected"}, {"expires_at": "2026-02-11"}, {"valid_from": "2999-01-01"},
    {"consent_status": "unrecorded"}])
def test_an_ineligible_registered_person_is_treated_like_an_unknown_face(client, lena, fields):
    enroll(client, "DEMO-1001", lena)
    edit(client, "DEMO-1001", **fields)
    before = len(alerts(client))
    res = live(client, "CAM-01", lena)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res.get("alert_id") is None
    assert "Ava" not in str(res) and len(alerts(client)) == before


def test_withdrawn_or_deactivated_people_are_never_matched(client, lena):
    enroll(client, "DEMO-1001", lena)
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/status", json={"status": "inactive"})
    assert live(client, "CAM-01", lena)["event"]["student"] is None
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/status", json={"status": "active"})
    edit(client, "DEMO-1001", consent_status="withdrawn")
    assert live(client, "CAM-02", lena)["event"]["student"] is None
