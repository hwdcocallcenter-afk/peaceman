"""One automatic registration date (Student.created_at); authorisation behaviour stays safe; webcam state is honest."""
from datetime import datetime, timedelta, timezone

from app import health
from app.main import app
from conftest import img


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse(ts):
    assert ts.endswith("Z")
    return datetime.fromisoformat(ts[:-1])


def person(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def new(c, code="REG-1", **extra):
    branch = c.get("/api/branches").json()[0]["id"]
    return c.post("/api/students", json={"student_code": code, "full_name": "Reg Test", "branch_id": branch, **extra})


def test_registration_date_is_set_automatically_by_the_server():
    before = now_utc()
    # created_at must never be an input
    props = app.openapi()["components"]["schemas"]["StudentIn"]["properties"]
    assert "created_at" not in props and "registered_at" not in props


def test_new_person_gets_created_at_now_and_client_value_is_ignored(client):
    before = now_utc()
    r = new(client, created_at="2001-01-01T00:00:00Z", registered_at="2001-01-01")
    assert r.status_code == 201
    got = parse(person(client, "REG-1")["created_at"])
    assert before - timedelta(seconds=2) <= got <= now_utc() + timedelta(seconds=2)


def test_editing_details_keeps_the_registration_date(client):
    new(client)
    p = person(client, "REG-1")
    r = client.put(f"/api/students/{p['id']}", json={"student_code": "REG-1", "full_name": "Renamed", "branch_id": p["branch"]["id"],
                                                     "monitoring_reason": "changed", "consent_status": "granted", "registered_district": "Hodan"})
    assert r.status_code == 200
    after = person(client, "REG-1")
    assert after["full_name"] == "Renamed" and after["created_at"] == p["created_at"]


def test_enrolling_a_face_keeps_the_registration_date(client, lena):
    new(client, consent_status="granted")
    p = person(client, "REG-1")
    assert client.post(f"/api/students/{p['id']}/enroll", files=img("a.jpg", lena)).status_code == 200
    assert person(client, "REG-1")["created_at"] == p["created_at"]
    client.post(f"/api/students/{p['id']}/status", json={"status": "inactive"})
    assert person(client, "REG-1")["created_at"] == p["created_at"]


def test_new_person_has_no_invented_authorisation_dates(client):
    new(client)
    p = person(client, "REG-1")
    assert p["valid_from"] is None and p["expires_at"] is None


def test_unapproved_or_unconsented_people_are_still_not_monitored(client):
    new(client, "REG-2")
    assert person(client, "REG-2")["monitoring"] != "Active"
    new(client, "REG-3", consent_status="granted", review_status="pending")
    assert person(client, "REG-3")["monitoring"] == "Review pending"


def test_an_existing_expiry_is_enforced_and_survives_an_edit_without_dates(client):
    new(client, "REG-4", consent_status="granted", expires_at="2020-01-01")
    p = person(client, "REG-4")
    assert p["monitoring"] == "Expired"
    client.put(f"/api/students/{p['id']}", json={"student_code": "REG-4", "full_name": "Still", "branch_id": p["branch"]["id"], "consent_status": "granted"})
    q = person(client, "REG-4")
    assert q["expires_at"] == "2020-01-01" and q["monitoring"] == "Expired"


def test_clearing_the_authorisation_period_is_audited_old_to_new(client):
    new(client, "REG-5", consent_status="granted", expires_at="2020-01-01")
    p = person(client, "REG-5")
    client.put(f"/api/students/{p['id']}", json={"student_code": "REG-5", "full_name": "Reg Test", "branch_id": p["branch"]["id"],
                                                 "consent_status": "granted", "valid_from": None, "expires_at": None})
    assert person(client, "REG-5")["expires_at"] is None
    log = client.get("/api/audit").json()
    rows = log if isinstance(log, list) else log.get("items", [])
    assert any("authorization period change" in r["action"] and "2020-01-01" in r["detail"] and "open" in r["detail"] for r in rows)


def test_a_browser_webcam_is_not_live_unless_frames_arrive(client, monkeypatch):
    cams = client.get("/api/cameras").json()
    web = next(c for c in cams if c["source_type"] == "webcam")
    t = [1000.0]
    monkeypatch.setattr(health, "clock", lambda: t[0])
    health.reset_all_trackers()
    assert client.put(f"/api/cameras/{web['id']}", json={"status": "online"}).status_code == 200
    now = next(c for c in client.get("/api/cameras").json() if c["id"] == web["id"])
    assert now["source_state"] == "LIVE"  # grace window right after Start webcam
    t[0] += 60  # no frame ever arrived
    stale = next(c for c in client.get("/api/cameras").json() if c["id"] == web["id"])
    assert stale["source_state"] == "DISCONNECTED" and stale["display_status"] == "OFFLINE" and "Start webcam" in stale["source_message"]
    health.get_tracker(web["id"], "webcam").on_frame()
    fresh = next(c for c in client.get("/api/cameras").json() if c["id"] == web["id"])
    assert fresh["source_state"] == "LIVE"
