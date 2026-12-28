"""Camera district labels and the administrator-only person sighting history."""
from datetime import timedelta

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import db as dbm
from app import llm, notify, service
from app.config import settings
from app.main import app
from conftest import img
from test_tenant_isolation import B, client_b, tenants  # noqa: F401  (fixtures: a second organization with a live sighting)

EXPECTED = {"CAM-01": "Hodan", "CAM-02": "Cabdicasiis", "CAM-03": "Wadajir", "CAM-04": "Yaaqshiid", "CAM-05": "Heliwaa"}


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def cam(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def decode(b):
    return cv2.imdecode(np.frombuffer(b, np.uint8), 1)


def live(c, code, data, **kw):
    """A frame from a camera, as the live pipeline submits it (manual 'lab-test' frames are not sightings)."""
    return c.post("/api/recognize", data={"camera_id": cam(c, code)["id"], "input_source": "live", **kw}, files=img("f.jpg", data)).json()


def enroll(c, code, data):
    r = c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img("a.jpg", data))
    assert r.status_code == 200, r.text


def edit(c, code, **fields):
    s = student(c, code)
    r = c.put(f"/api/students/{s['id']}", json={"student_code": s["student_code"], "full_name": s["full_name"],
                                                "branch_id": s["branch"]["id"], **fields})
    assert r.status_code == 200, r.text


def history(c, **params):
    r = c.get("/api/person-history", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def audit(c, q=None):
    return c.get("/api/audit", params={"limit": 300, **({"q": q} if q else {})}).json()


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1000.0}
    monkeypatch.setattr(service, "_clock", lambda: t["now"])
    return t


def set_ts(event_id, when):
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, event_id).ts = when
        s.commit()


# ---- 1. mapping
def test_cameras_have_the_configured_districts_everywhere(client, lena):
    assert {c["code"]: c["district"] for c in client.get("/api/cameras").json()} == EXPECTED
    assert {h["code"]: h["district"] for h in client.get("/api/cameras/health").json()} == EXPECTED
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-02", lena)
    assert res["event"]["camera"]["district"] == "Cabdicasiis"
    alert = next(a for a in client.get("/api/alerts").json() if a["id"] == res["alert_id"])
    assert alert["event"]["camera"]["district"] == "Cabdicasiis"
    assert next(e for e in client.get("/api/events").json() if e["id"] == res["event"]["id"])["camera"]["district"] == "Cabdicasiis"
    import sqlite3
    with sqlite3.connect(settings.database_path) as con:  # stored on the camera record, not in the frontend
        assert dict(con.execute("select code, district from cameras")) == EXPECTED


def test_defaults_fill_only_missing_labels_and_never_overwrite_edits(client):
    with dbm.session_factory(system=True) as s:
        for c in s.query(dbm.Camera):
            c.district = None
        s.query(dbm.Camera).filter_by(code="CAM-03").one().district = "Custom label"
        s.commit()
        assert service.apply_default_districts(s) == 4
    got = {c["code"]: c["district"] for c in client.get("/api/cameras").json()}
    assert got == {**EXPECTED, "CAM-03": "Custom label"}


# ---- 2. editing is admin-only and audited
def test_admin_edits_district_and_it_is_audited_and_displayed(client):
    c3 = cam(client, "CAM-03")
    r = client.put(f"/api/cameras/{c3['id']}", json={"district": "  Karaan  "})
    assert r.status_code == 200 and r.json()["district"] == "Karaan"
    assert cam(client, "CAM-03")["district"] == "Karaan" and next(h for h in client.get("/api/cameras/health").json() if h["code"] == "CAM-03")["district"] == "Karaan"
    row = next(a for a in audit(client) if a["action"] == "camera CAM-03 district label changed")
    assert row["actor"] == "admin" and row["detail"] == "Wadajir -> Karaan (configured label, not verified)" and row["ts"]
    n = len([a for a in audit(client) if "district label changed" in a["action"]])
    client.put(f"/api/cameras/{c3['id']}", json={"district": "Karaan"})  # unchanged: no new entry
    assert len([a for a in audit(client) if "district label changed" in a["action"]]) == n
    assert client.put(f"/api/cameras/{c3['id']}", json={"district": ""}).json()["district"] is None  # cleared
    assert client.put(f"/api/cameras/{c3['id']}", json={"district": "x" * 81}).status_code == 422


def test_district_edit_requires_admin(client):
    c1 = cam(client, "CAM-01")
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert rv.put(f"/api/cameras/{c1['id']}", json={"district": "Elsewhere"}).status_code == 403
    with TestClient(app) as anon:
        assert anon.put(f"/api/cameras/{c1['id']}", json={"district": "Elsewhere"}).status_code in (401, 403)
    assert cam(client, "CAM-01")["district"] == "Hodan"


# ---- 3. sites and tenants are untouched by districts
def test_district_label_never_changes_site_logic_or_cross_site_warnings(client, lena):
    enroll(client, "DEMO-1001", lena)  # registered at Riverside
    c1, c2 = cam(client, "CAM-01"), cam(client, "CAM-02")
    branch_before = (c1["branch"], c2["branch"])
    client.put(f"/api/cameras/{c2['id']}", json={"district": "Hodan"})  # same label as a Riverside camera
    client.put(f"/api/cameras/{c1['id']}", json={"district": "Cabdicasiis"})
    assert (cam(client, "CAM-01")["branch"], cam(client, "CAM-02")["branch"]) == branch_before
    assert len(client.get("/api/branches").json()) == 3
    at_home = live(client, "CAM-01", lena)
    away = live(client, "CAM-02", lena)
    assert at_home["outcome"] == "normal" and away["outcome"] == "cross_branch" and away["alert_id"]  # decided by site only
    assert away["event"]["observed_branch"]["name"] == "Hillcrest Campus"


def test_person_history_is_tenant_scoped(client, client_b, tenants, lena):  # noqa: F811
    own = history(client)
    assert all(i["site"]["name"] != "B-Branch" and i["person"]["student_code"] != "B-STU-1" for i in own["items"])
    theirs = client_b.get("/api/person-history").json()
    assert [i["person"]["student_code"] for i in theirs["items"]] == ["B-STU-1"]
    assert client.get("/api/person-history", params={"student_id": tenants["student"]}).status_code == 404  # B's person id
    assert client_b.get("/api/person-history", params={"student_id": student(client, "DEMO-1001")["id"]}).status_code == 404


# ---- 4/5. history: access, content, order, filters
def test_history_is_administrator_only(client, lena):
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert rv.get("/api/person-history").status_code == 403
    with TestClient(app) as anon:
        assert anon.get("/api/person-history").status_code == 401


def make_sightings(c, lena, clock):
    """DEMO-1001 seen at CAM-01 (Hodan), CAM-04 (Yaaqshiid), CAM-02 (Cabdicasiis); DEMO-2001 needs a different face, so one person."""
    enroll(c, "DEMO-1001", lena)
    ids = {}
    for code in ("CAM-02", "CAM-01", "CAM-04"):  # created out of time order on purpose
        ids[code] = live(c, code, lena)["event"]["id"]
    # Pinned to 06:00 UTC two days ago (not "now"): the tests filter by calendar day in the display time zone (UTC+3) and the sightings are up
    # to 5 hours apart, so a base time late in the UTC evening used to push the later sightings onto the next local day and fail the test.
    base = dbm.utcnow().replace(hour=6, minute=0, second=0, microsecond=0) - timedelta(days=2)
    set_ts(ids["CAM-01"], base)
    set_ts(ids["CAM-04"], base + timedelta(hours=5))
    set_ts(ids["CAM-02"], base + timedelta(days=1, hours=1))
    return ids, base


def test_sighting_fields_and_chronological_order(client, lena, clock):
    ids, base = make_sightings(client, lena, clock)
    h = history(client)
    assert [i["camera"]["code"] for i in h["items"]] == ["CAM-01", "CAM-04", "CAM-02"]  # oldest first
    assert [i["camera"]["code"] for i in history(client, order="desc")["items"]] == ["CAM-02", "CAM-04", "CAM-01"]
    first = h["items"][0]
    assert first["person"]["full_name"] == "Ava Thornton" and first["person"]["student_code"] == "DEMO-1001"
    assert first["camera"] == {"id": cam(client, "CAM-01")["id"], "code": "CAM-01", "name": "Main Gate", "district": "Hodan", "district_verified": False}
    assert first["site"]["name"] == "Riverside Campus" and first["registered_site"]["name"] == "Riverside Campus"
    assert first["ts"] == base.isoformat() + "Z" and first["ts"].endswith("Z") and "UTC" in h["timezone"]  # exact, with timezone
    assert first["verification"] == "provisional" and first["verified_by"] is None
    assert first["similarity"] > settings.similarity_threshold and first["alert"]["id"]
    assert first["evidence"] == {"available": False, "url": None}  # evidence is off: nothing is claimed
    assert "provisional match candidate" in h["notice"] and "not verified" in h["notice"]
    assert h["sources"]["recorded_video_search"] is False and "No video recordings" in h["sources"]["note"]
    assert h["items"][2]["outcome"] == "cross_branch" and h["items"][2]["site"]["name"] == "Hillcrest Campus"


def test_filters_by_person_district_camera_site_and_dates(client, lena, clock):
    ids, base = make_sightings(client, lena, clock)
    pid = student(client, "DEMO-1001")["id"]
    codes = lambda **p: [i["camera"]["code"] for i in history(client, **p)["items"]]
    assert codes(student_id=pid) == ["CAM-01", "CAM-04", "CAM-02"]
    assert codes(q="thornton") == ["CAM-01", "CAM-04", "CAM-02"] and codes(q="DEMO-1001") == ["CAM-01", "CAM-04", "CAM-02"]
    assert codes(q="nobody-by-this-name") == []
    assert codes(district="Hodan") == ["CAM-01"] and codes(district="Cabdicasiis") == ["CAM-02"] and codes(district="Heliwaa") == []
    assert codes(camera_id=cam(client, "CAM-04")["id"]) == ["CAM-04"]
    hill = next(b["id"] for b in client.get("/api/branches").json() if b["name"] == "Hillcrest Campus")
    riv = next(b["id"] for b in client.get("/api/branches").json() if b["name"] == "Riverside Campus")
    assert codes(branch_id=hill) == ["CAM-02"] and codes(branch_id=riv) == ["CAM-01", "CAM-04"]
    day0, day1 = base.strftime("%Y-%m-%d"), (base + timedelta(days=1)).strftime("%Y-%m-%d")
    assert codes(date_from=day0, date_to=day0) == ["CAM-01", "CAM-04"]
    assert codes(date_from=day1, date_to=day1) == ["CAM-02"]
    assert codes(date_from="2999-01-01") == []
    assert codes(district="Hodan", camera_id=cam(client, "CAM-04")["id"]) == []  # filters combine
    assert client.get("/api/person-history", params={"date_from": "bad"}).status_code == 400


def test_only_real_live_identified_sightings_appear(client, lena, messi, relaxed_gates):
    enroll(client, "DEMO-1001", lena)
    stranger = cv2.imencode(".jpg", cv2.resize(decode(messi), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))[1].tobytes()
    manual = client.post("/api/recognize", data={"camera_id": cam(client, "CAM-01")["id"]}, files=img("f.jpg", lena)).json()
    assert manual["event"]["input_source"] == "lab-test"
    unknown = live(client, "CAM-04", stranger)
    assert unknown["outcome"] == "unrecognized" and unknown["event"]["student"] is None and unknown.get("alert_id") is None
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "offline"})  # technical events exist too
    assert history(client)["items"] == []  # seeded samples, manual tests, unknown faces and technical events are not sightings
    genuine = live(client, "CAM-02", lena)
    assert [i["event_id"] for i in history(client)["items"]] == [genuine["event"]["id"]]


def test_unknown_and_uncertain_faces_get_no_identity_or_alert_and_no_history(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    variant = cv2.imencode(".jpg", cv2.resize(decode(lena), None, fx=0.8, fy=0.8))[1].tobytes()
    monkeypatch.setattr(settings, "similarity_threshold", 0.99)  # a real variant (~0.9) is now "uncertain"
    res = live(client, "CAM-01", variant)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res.get("alert_id") is None
    assert history(client)["items"] == []


# ---- consent / approval / expiry / revocation
@pytest.mark.parametrize("fields,reason", [
    ({"review_status": "pending"}, "Review pending"), ({"review_status": "rejected"}, "Rejected"),
    ({"expires_at": "2026-02-11"}, "Expired"), ({"valid_from": "2999-01-01"}, "Not yet valid"),
    ({"consent_status": "unrecorded"}, "Consent required")])
def test_history_is_restricted_while_a_person_is_not_eligible(client, lena, fields, reason):
    enroll(client, "DEMO-1001", lena)
    live(client, "CAM-01", lena)
    pid = student(client, "DEMO-1001")["id"]
    assert len(history(client, student_id=pid)["items"]) == 1
    edit(client, "DEMO-1001", **fields)
    h = history(client, student_id=pid)
    assert h["items"] == [] and h["restricted"] == reason
    assert history(client)["items"] == []  # also absent from the unfiltered view
    edit(client, "DEMO-1001", review_status="approved", expires_at=None, valid_from=None, consent_status="granted")
    assert len(history(client, student_id=pid)["items"]) == 1  # visible again once eligible


def test_deactivated_person_has_no_history_view(client, lena):
    enroll(client, "DEMO-1001", lena)
    live(client, "CAM-01", lena)
    pid = student(client, "DEMO-1001")["id"]
    client.post(f"/api/students/{pid}/status", json={"status": "inactive"})
    assert history(client, student_id=pid)["restricted"] == "Disabled"


def test_consent_withdrawal_stops_matching_and_erases_history_and_is_audited(client, lena):
    enroll(client, "DEMO-1001", lena)
    live(client, "CAM-01", lena)
    pid = student(client, "DEMO-1001")["id"]
    edit(client, "DEMO-1001", consent_status="withdrawn")
    h = history(client, student_id=pid)
    assert h["items"] == [] and h["restricted"] == "Consent withdrawn"
    assert student(client, "DEMO-1001")["templates"] == 0
    assert all(e["student"] is None or e["student"]["student_code"] != "DEMO-1001" for e in client.get("/api/events?limit=200").json())  # removed, not just hidden
    row = next(a for a in audit(client) if a["action"] == f"consent change person {pid}")
    assert "sightings=2" in row["detail"] and "templates=1" in row["detail"]  # 1 live + the seeded sample record of this person and row["actor"] == "admin"
    assert live(client, "CAM-02", lena)["event"]["student"] is None  # matching stopped immediately


# ---- evidence, retention, audit
def test_evidence_only_when_it_really_exists_and_access_is_audited(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    no_ev = live(client, "CAM-01", lena)["event"]["id"]
    assert client.get(f"/api/events/{no_ev}/evidence").status_code == 404
    monkeypatch.setattr(settings, "evidence_enabled", True)
    with_ev = live(client, "CAM-02", lena)["event"]["id"]
    items = {i["event_id"]: i for i in history(client)["items"]}
    assert items[no_ev]["evidence"] == {"available": False, "url": None}
    assert items[with_ev]["evidence"] == {"available": True, "url": f"/api/events/{with_ev}/evidence"}
    assert client.get(items[with_ev]["evidence"]["url"]).content[:2] == b"\xff\xd8"
    assert any(a["action"] == f"GET /api/events/{with_ev}/evidence" for a in audit(client))  # evidence access audited
    with TestClient(app) as anon:
        assert anon.get(f"/api/events/{with_ev}/evidence").status_code == 401


def test_retention_removes_old_sightings_and_their_evidence(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "evidence_enabled", True)
    enroll(client, "DEMO-1001", lena)
    ev = live(client, "CAM-01", lena)["event"]["id"]
    set_ts(ev, dbm.utcnow() - timedelta(days=settings.retention_days + 5))
    assert client.post("/api/admin/retention-run").json()["deleted_events"] >= 1
    assert history(client)["items"] == [] and client.get(f"/api/events/{ev}/evidence").status_code == 404


def test_every_history_search_is_audited_without_names(client, lena):
    enroll(client, "DEMO-1001", lena)
    live(client, "CAM-01", lena)
    history(client, q="Thornton", district="Hodan")
    history(client, student_id=student(client, "DEMO-1001")["id"])
    rows = [a for a in audit(client) if a["action"] == "person history search"]
    assert len(rows) == 2 and all(r["actor"] == "admin" and r["status_code"] == 200 for r in rows)
    assert "district='Hodan'" in rows[1]["detail"] and "text_query=yes" in rows[1]["detail"] and "results=1" in rows[1]["detail"]
    assert "Thornton" not in str([r["detail"] for r in rows])


# ---- duplicates and verification
def test_repeated_frames_make_one_sighting_but_a_later_visit_makes_another(client, lena, clock):
    enroll(client, "DEMO-1001", lena)
    first = live(client, "CAM-01", lena)
    for _ in range(4):
        clock["now"] += 3  # still in view: gaps shorter than the presence gap
        assert live(client, "CAM-01", lena)["deduplicated"]
    assert len(history(client)["items"]) == 1
    clock["now"] += 60  # left, then returned
    back = live(client, "CAM-01", lena)
    assert not back["deduplicated"] and back["event"]["id"] != first["event"]["id"]
    assert len(history(client)["items"]) == 2


def test_verification_status_follows_human_review(client, lena, clock):
    enroll(client, "DEMO-1001", lena)
    a = live(client, "CAM-01", lena)
    clock["now"] += 100
    b = live(client, "CAM-02", lena)
    clock["now"] += 100
    c = live(client, "CAM-04", lena)
    review = lambda res, action, notes: client.post(f"/api/alerts/{res['alert_id']}/review", json={"action": action, "notes": notes})
    assert review(a, "confirm", "Verified on site by duty officer").status_code == 200
    assert review(b, "false_positive", "Different person").status_code == 200
    by_event = {i["event_id"]: i for i in history(client)["items"]}
    assert by_event[a["event"]["id"]]["verification"] == "confirmed" and by_event[a["event"]["id"]]["verified_by"] == "admin"
    assert by_event[a["event"]["id"]]["verified_at"]
    assert by_event[b["event"]["id"]]["verification"] == "rejected"
    assert by_event[c["event"]["id"]]["verification"] == "provisional" and by_event[c["event"]["id"]]["verified_by"] is None


# ---- notifications and reports show the district
def test_notification_text_and_reports_carry_the_configured_district(client, lena, monkeypatch):
    monkeypatch.setattr(notify, "run_inline", True)
    sent = []
    monkeypatch.setattr(settings, "sms_provider", "twilio")
    monkeypatch.setattr(settings, "twilio_account_sid", "ACtest")
    monkeypatch.setattr(settings, "twilio_auth_token", "t")
    monkeypatch.setattr(settings, "twilio_from", "+15550000000")
    monkeypatch.setattr(notify, "transport", lambda url, form, u, p: sent.append(form) or 201)
    client.post("/api/notifications/recipients", json={"name": "Duty", "phone": "+15551234567"})
    captured = {}
    monkeypatch.setattr(llm, "generate", lambda task, payload: captured.__setitem__(task, payload) or {"text": "x", "source": "fallback", "note": ""})
    client.post("/api/ai/daily-summary", json={})
    baseline = captured["daily_summary"]["districts"].get("Hodan", 0)
    from conftest import make_cameras_real
    make_cameras_real()  # demo footage never sends text messages; this test is about the real-source path
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-01", lena)
    body = sent[0]["Body"]
    assert "Hodan district, configured label" in body and "not proof" in body
    client.post(f"/api/ai/alerts/{res['alert_id']}", json={"mode": "summary"})
    assert "configured district: Hodan" in captured["alert_summary"]["camera"]
    client.post("/api/ai/daily-summary", json={})
    assert captured["daily_summary"]["districts"].get("Hodan") == baseline + 1
    assert "districts" in llm.ALLOWED_STAT_FIELDS

