"""Event date and time: captured by the system, stored in UTC, shown in Mogadishu time, kept with the snapshot."""
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np
import pytest

from app import db as dbm
from app import service
from app.config import settings
from app.main import app
from conftest import img


def cam(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def enroll(c, code, data):
    assert c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img("a.jpg", data)).status_code == 200


def live(c, code, data, **extra):
    return c.post("/api/recognize", data={"camera_id": cam(c, code)["id"], "input_source": "live", **extra}, files=img("f.jpg", data)).json()


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse(ts: str) -> datetime:
    assert ts.endswith("Z")  # the API always states that the instant is UTC
    return datetime.fromisoformat(ts[:-1])


@pytest.fixture
def snaps(monkeypatch):
    monkeypatch.setattr(settings, "evidence_enabled", True)


# ---------------------------------------------------------------- automatic, never entered by a person
def test_the_event_time_is_taken_from_the_system_clock_and_cannot_be_supplied(client, lena):
    enroll(client, "DEMO-1001", lena)
    before = now_utc()
    res = live(client, "CAM-01", lena, ts="2001-01-01T00:00:00Z", timestamp="2001-01-01", detected_at="2001-01-01", event_time="2001-01-01")
    after = now_utc()
    ts = parse(res["event"]["ts"])
    assert before - timedelta(seconds=1) <= ts <= after + timedelta(seconds=1)  # the system's own clock, not the 2001 values sent


def test_no_endpoint_accepts_a_date_or_time_for_an_event():
    """Every route and body schema is checked: nothing lets a user type an event timestamp."""
    spec = app.openapi()
    banned = {"ts", "timestamp", "detected_at", "event_time", "event_ts", "captured_at", "created_at", "evidence_at", "time"}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            names = {p["name"] for p in op.get("parameters", [])}
            body = op.get("requestBody", {}).get("content", {})
            for media in body.values():
                schema = media.get("schema", {})
                if "$ref" in schema:
                    schema = spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
                names |= set(schema.get("properties", {}))
            assert not (names & banned), f"{method.upper()} {path} accepts {names & banned}"


def test_event_time_is_created_for_every_valid_detection_and_not_for_other_actions(client, lena):
    enroll(client, "DEMO-1001", lena)  # registering a face is not a detection
    with dbm.session_factory(system=True) as s:
        live_events = s.query(dbm.Event).filter(dbm.Event.input_source != "sample").count()
    assert live_events == 0
    first = live(client, "CAM-01", lena)
    nothing = live(client, "CAM-02", np.full((300, 300, 3), 120, np.uint8).tobytes())  # not a face / not an image
    assert first["event"]["ts"] and nothing["outcome"] in ("technical", "rejected")


# ---------------------------------------------------------------- stored in UTC, shown in Mogadishu
def test_the_stored_value_is_utc_not_the_computers_local_time(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-01", lena)
    with sqlite3.connect(settings.database_path) as con:
        raw = con.execute("select ts from events where id=?", (res["event"]["id"],)).fetchone()[0]
    stored = datetime.fromisoformat(raw)
    assert abs((stored - now_utc()).total_seconds()) < 10  # equal to UTC "now", whatever zone this computer is set to
    assert res["event"]["ts"] == stored.isoformat() + "Z"
    assert abs((dbm.utcnow() - now_utc()).total_seconds()) < 1 and dbm.utcnow().tzinfo is None


def test_every_page_of_data_shows_the_same_instant_and_its_mogadishu_wall_time(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-02", lena)
    eid = res["event"]["id"]
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, eid).ts = datetime(2026, 10, 25, 6, 30, 15, 250000)  # 09:30:15 in Mogadishu
        s.commit()
    expected_utc, expected_local = "2026-10-25T06:30:15.250000Z", "2026-10-25 09:30:15"
    views = {
        "events": next(e for e in client.get("/api/events?limit=200").json() if e["id"] == eid),
        "alerts": next(a for a in client.get("/api/alerts").json() if a["id"] == res["alert_id"])["event"],
        "history": client.get("/api/person-history").json()["items"][0],
        "archive": next(e for e in client.get("/api/snapshots", params={"availability": "all"}).json()["items"] if e["id"] == eid),
        "camera": cam(client, "CAM-02")["last_event"],
        "dashboard": next(e for e in client.get("/api/dashboard").json()["recent"] if e["id"] == eid),
    }
    for name, v in views.items():
        assert v["ts"] == expected_utc, name
        msg = v["message"]
        assert msg["timezone"] == "Africa/Mogadishu" and msg["time_local"] == expected_local, name
        assert msg["so"]["time"] == f"Waqtiga (Africa/Mogadishu): {expected_local}", name
    assert client.get("/api/config").json()["timezone"] == "Africa/Mogadishu"
    # a stored winter/summer-independent check: Mogadishu is a fixed UTC+3 (no daylight saving)
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, eid).ts = datetime(2026, 1, 15, 21, 30, 0)
        s.commit()
    assert next(e for e in client.get("/api/events?limit=200").json() if e["id"] == eid)["message"]["time_local"] == "2026-01-16 00:30:00"  # date rolls over


# ---------------------------------------------------------------- saved together with camera, district, site and snapshot
def test_the_time_is_saved_with_the_event_camera_district_site_and_genuine_snapshot(client, lena, snaps):
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "online"})
    enroll(client, "DEMO-1001", lena)
    before = now_utc()
    res = live(client, "CAM-05", lena)
    after = now_utc()
    eid = res["event"]["id"]
    with sqlite3.connect(settings.database_path) as con:
        row = con.execute("select ts, camera_id, observed_branch_id, evidence is not null, evidence_at, evidence_source from events where id=?", (eid,)).fetchone()
    ts, camera_id, branch_id, has_blob, ev_at, src = row
    assert before - timedelta(seconds=1) <= datetime.fromisoformat(ts) <= after + timedelta(seconds=1)
    assert camera_id == cam(client, "CAM-05")["id"] and branch_id == cam(client, "CAM-05")["branch"]["id"] and has_blob == 1 and src == "live"
    assert abs((datetime.fromisoformat(ev_at) - datetime.fromisoformat(ts)).total_seconds()) < 2  # the snapshot is of THIS moment
    e = next(a for a in client.get("/api/alerts").json() if a["id"] == res["alert_id"])["event"]
    assert (e["camera"]["code"], e["camera"]["name"], e["camera"]["district"], e["observed_branch"]["name"]) == ("CAM-05", "Local Webcam (Demo)", "Heliwaa", "Riverside Campus")
    assert e["evidence_info"]["captured_at"] == ev_at.replace(" ", "T") + "Z" or e["evidence_info"]["captured_at"].startswith(ev_at[:19].replace(" ", "T"))
    assert client.get(f"/api/events/{eid}/evidence").status_code == 200


def test_the_snapshot_and_its_time_are_kept_and_removed_together_by_retention(client, lena, snaps):
    enroll(client, "DEMO-1001", lena)
    eid = live(client, "CAM-01", lena)["event"]["id"]
    assert next(e for e in client.get("/api/snapshots").json()["items"] if e["id"] == eid)["evidence_info"]["captured_at"]
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, eid).ts = dbm.utcnow() - timedelta(days=settings.retention_days + 2)
        s.commit()
    client.post("/api/admin/retention-run")
    with sqlite3.connect(settings.database_path) as con:
        assert con.execute("select count(*) from events where id=?", (eid,)).fetchone()[0] == 0  # time, snapshot metadata and blob go as one row
    assert client.get(f"/api/events/{eid}/evidence").status_code == 404


# ---------------------------------------------------------------- leaving and returning
def test_continuous_presence_keeps_one_time_and_a_return_gets_a_new_later_time(client, lena, monkeypatch):
    t = {"now": 1000.0}
    monkeypatch.setattr(service, "_clock", lambda: t["now"])
    enroll(client, "DEMO-1001", lena)
    first = live(client, "CAM-01", lena)
    ts1 = first["event"]["ts"]
    for _ in range(4):  # still in view
        t["now"] += 3
        again = live(client, "CAM-01", lena)
        assert again["deduplicated"] and again["event"]["id"] == first["event"]["id"] and again["event"]["ts"] == ts1  # no new row, same time
    time.sleep(0.05)
    t["now"] += 60  # left for longer than the presence gap
    back = live(client, "CAM-01", lena)
    assert not back["deduplicated"] and back["event"]["id"] != first["event"]["id"]
    assert parse(back["event"]["ts"]) > parse(ts1)  # its own, later moment
    items = client.get("/api/person-history").json()["items"]
    assert [i["event_id"] for i in items] == [first["event"]["id"], back["event"]["id"]] and items[0]["ts"] < items[1]["ts"]


# ---------------------------------------------------------------- registration date is a different thing
def test_registration_date_is_separate_from_detection_time(client, lena):
    with dbm.session_factory(system=True) as s:
        s.query(dbm.Student).filter_by(student_code="DEMO-1001").one().created_at = datetime(2025, 3, 1, 9, 0, 0)
        s.commit()
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-01", lena)
    e = next(a for a in client.get("/api/alerts").json() if a["id"] == res["alert_id"])["event"]
    assert e["student"]["registered_at"] == "2025-03-01T09:00:00Z"            # when the person was registered
    assert e["ts"] != e["student"]["registered_at"] and parse(e["ts"]) > datetime(2025, 3, 1) + timedelta(days=400)  # when they were detected
    s1 = student(client, "DEMO-1001")  # editing the person changes neither
    client.put(f"/api/students/{s1['id']}", json={"student_code": s1["student_code"], "full_name": s1["full_name"], "branch_id": s1["branch"]["id"], "registered_district": "Hodan"})
    again = next(a for a in client.get("/api/alerts").json() if a["id"] == res["alert_id"])["event"]
    assert again["ts"] == e["ts"] and again["student"]["registered_at"] == "2025-03-01T09:00:00Z"
    assert student(client, "DEMO-1001")["created_at"] == "2025-03-01T09:00:00Z"


def test_a_detection_never_inherits_the_registration_time_even_for_a_brand_new_person(client, lena):
    created = client.post("/api/students", json={"student_code": "NEW-77", "full_name": "Test Person", "branch_id": 1, "consent_status": "granted"}).json()
    assert client.post(f"/api/students/{created['id']}/enroll", files=img("a.jpg", lena)).status_code == 200
    time.sleep(0.05)
    res = live(client, "CAM-01", lena)
    assert res["event"]["student"]["student_code"] == "NEW-77"
    assert parse(res["event"]["ts"]) > parse(created["created_at"])  # detected after being registered: two different instants


# ---------------------------------------------------------------- nothing invented
def test_seeded_sample_rows_are_never_shown_as_a_cameras_latest_detection(client, lena):
    with dbm.session_factory(system=True) as s:
        assert s.query(dbm.Event).filter_by(input_source="sample").count() > 0  # fictional rows exist in a new demo database
    assert all(cam(client, c)["last_event"] is None for c in ("CAM-01", "CAM-02", "CAM-03"))  # so no invented time appears on a camera
    assert not [e for e in client.get("/api/events", params={"real_only": "true", "limit": 100}).json() if e["input_source"] == "sample"]
    assert [e for e in client.get("/api/events", params={"limit": 100}).json() if e["input_source"] == "sample"]  # still available, labelled, elsewhere
    enroll(client, "DEMO-1001", lena)
    real = live(client, "CAM-01", lena)
    assert cam(client, "CAM-01")["last_event"]["id"] == real["event"]["id"]


def test_an_unknown_face_event_also_gets_a_system_time_and_no_registration_time(client, lena):
    res = live(client, "CAM-02", lena)  # nobody enrolled
    assert res["event"]["student"] is None and parse(res["event"]["ts"]) <= now_utc() + timedelta(seconds=1)
