"""Camera source states (LIVE / VIDEO DEMO / DISCONNECTED / UNCONFIGURED), server-side USB camera workers, combined
alert filters, and timestamp fidelity.

USB-camera worker tests use a FAKE capture device (cv2.VideoCapture is replaced) so that conflicts, unplugging and
reconnection can be exercised deterministically. They prove the worker logic, NOT that a real second USB camera works;
real-hardware behaviour is checked separately by scripts/probe_local_cameras.py.
"""
import sqlite3
import threading
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import db as dbm
from app import health, live, service
from app.config import settings
from app.main import app
from conftest import img
from test_tenant_isolation import B, client_b, tenants  # noqa: F401


# ------------------------------------------------------------------ helpers
def cam(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def hp(c, code):
    return next(x for x in c.get("/api/cameras/health").json() if x["code"] == code)


def put(c, code, **body):
    return c.put(f"/api/cameras/{cam(c, code)['id']}", json=body)


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def wait_for(fn, timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.2)


class FakeCap:
    """Stands in for a USB camera. `modes` maps device index -> behaviour; `active` is the set of indices currently open."""
    modes: dict = {}
    active: set = set()
    held_elsewhere: set = set()  # indices another program is using: opening fails
    open_log: list = []
    max_simultaneous: dict = {}
    lock = threading.Lock()

    def __init__(self, src, backend=None):
        self.index = src if isinstance(src, int) else None
        self._open = False
        self._reads = 0
        mode = self.modes.get(self.index, "missing")
        with FakeCap.lock:
            FakeCap.open_log.append(self.index)
            if mode in ("missing", "drop") or self.index in FakeCap.active or self.index in FakeCap.held_elsewhere:
                return  # exclusive access, like a real webcam
            FakeCap.active.add(self.index)
            self._open = True

    def isOpened(self):
        return self._open

    def read(self):
        mode = self.modes.get(self.index)
        time.sleep(0.04)
        if not self._open or mode in ("drop", "missing"):
            return False, None
        self._reads += 1
        return True, np.full((120, 160, 3), 80, np.uint8)

    def release(self):
        with FakeCap.lock:
            if self._open:
                FakeCap.active.discard(self.index)
                self._open = False

    def set(self, *a):
        return True


@pytest.fixture
def fake_usb(monkeypatch):
    FakeCap.modes, FakeCap.active, FakeCap.held_elsewhere, FakeCap.open_log = {}, set(), set(), []
    monkeypatch.setattr(cv2, "VideoCapture", FakeCap)
    monkeypatch.setattr(health, "RETRY_EVERY_S", 0.3)
    return FakeCap


@pytest.fixture
def live_client(client, monkeypatch):
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    yield client
    live.manager.stop_all()


# ------------------------------------------------------------------ source states
def test_demo_cameras_are_video_demo_never_live_and_say_so(client):
    for code in ("CAM-01", "CAM-02", "CAM-03", "CAM-04"):
        c = cam(client, code)
        assert c["source_state"] == "VIDEO DEMO" and c["is_live"] is False and "not a real CCTV feed" in c["source_message"]
        assert hp(client, code)["health_state"] == "demo"
    assert cam(client, "CAM-05")["source_state"] == "DISCONNECTED" and "browser webcam is not running" in cam(client, "CAM-05")["source_message"].lower()
    put(client, "CAM-05", status="online")
    assert cam(client, "CAM-05")["source_state"] == "LIVE"
    assert client.get("/api/dashboard").json()["camera_states"] == {"VIDEO DEMO": 4, "LIVE": 1}


def test_unconfigured_state_and_message(client):
    r = put(client, "CAM-04", source_type="none")
    assert r.status_code == 200
    c = cam(client, "CAM-04")
    assert c["source_state"] == "UNCONFIGURED" and "No camera source is configured" in c["source_message"] and c["is_live"] is False
    assert c["last_frame_at"] is None and c["source_host"] is None and c["monitoring"] is False
    h = hp(client, "CAM-04")
    assert h["health_state"] == "unconfigured" and h["metrics"] is False and "nothing to monitor" in h["note"]
    assert client.get("/api/dashboard").json()["camera_states"]["UNCONFIGURED"] == 1
    # a USB/IP camera whose source was never filled in is also UNCONFIGURED, never "live" or invented
    with dbm.session_factory(system=True) as s:
        row = s.query(dbm.Camera).filter_by(code="CAM-03").one()
        row.source_type, row.source_url_enc, row.status = "local_device", None, "offline"
        s.commit()
    assert cam(client, "CAM-03")["source_state"] == "UNCONFIGURED"


def test_disconnected_vs_live_for_configured_real_sources(client):
    put(client, "CAM-03", source_type="ip", source_url="rtsp://10.0.0.9:554/stream")  # workers disabled: nothing is connected
    c = cam(client, "CAM-03")
    assert c["source_state"] == "DISCONNECTED" and c["is_live"] is True and "reconnection is retried" in c["source_message"]
    put(client, "CAM-02", source_type="local_device", source_url="2")
    assert cam(client, "CAM-02")["source_state"] == "DISCONNECTED" and cam(client, "CAM-02")["source_host"] == "USB device 2"
    with dbm.session_factory(system=True) as s:  # a worker reports it connected
        s.query(dbm.Camera).filter_by(code="CAM-03").one().status = "online"
        s.commit()
    assert cam(client, "CAM-03")["source_state"] == "DISCONNECTED"  # the stored flag alone is not proof: no fresh picture has arrived
    from app import health
    health.get_tracker(cam(client, "CAM-03")["id"], "server").on_frame()  # a fresh frame really arrives
    assert cam(client, "CAM-03")["source_state"] == "LIVE"


def test_prerecorded_file_is_never_live_even_while_playing(live_client):
    c = live_client
    settings.demo_media_dir.mkdir(parents=True, exist_ok=True)
    vw = cv2.VideoWriter(str(settings.demo_media_dir / "x.avi"), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 120))
    for _ in range(20):
        vw.write(np.full((120, 160, 3), 100, np.uint8))
    vw.release()
    put(c, "CAM-04", source_type="video_file", source_url="x.avi")
    assert wait_for(lambda: hp(c, "CAM-04")["health_state"] == "healthy")
    assert cam(c, "CAM-04")["source_state"] == "VIDEO DEMO" and cam(c, "CAM-04")["status"] == "demo"


# ------------------------------------------------------------------ USB camera configuration
def test_usb_device_configuration_validation_encryption_and_conflicts(client):
    for bad in ("abc", "-1", "10", "99", "1.5", ""):
        assert put(client, "CAM-03", source_type="local_device", source_url=bad).status_code == 422, bad
    assert put(client, "CAM-03", source_type="local_device").status_code == 422
    ok = put(client, "CAM-03", source_type="local_device", source_url="1")
    assert ok.status_code == 200 and ok.json()["source_host"] == "USB device 1" and ok.json()["is_live"] is True
    assert put(client, "CAM-03", source_type="local_device", source_url="1").status_code == 200  # same camera, same device: fine
    clash = put(client, "CAM-02", source_type="local_device", source_url="1")
    assert clash.status_code == 409 and "already assigned to CAM-03" in clash.json()["detail"]
    assert put(client, "CAM-02", source_type="local_device", source_url="2").status_code == 200  # distinct devices coexist
    with sqlite3.connect(settings.database_path) as con:
        enc = con.execute("select source_url_enc from cameras where code='CAM-03'").fetchone()[0]
    assert enc.startswith("gAAAA")  # the device index is stored encrypted like every other source
    assert any("PUT /api/cameras/" in a["action"] for a in client.get("/api/audit?limit=200").json())


def test_usb_configuration_is_admin_only(client):
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        r = rv.put(f"/api/cameras/{cam(client, 'CAM-03')['id']}", json={"source_type": "local_device", "source_url": "0"})
        assert r.status_code == 403
        assert rv.get("/api/cameras/local-devices").status_code == 403
    assert cam(client, "CAM-03")["source_type"] == "simulated"


# ------------------------------------------------------------------ USB workers (fake devices)
def test_two_usb_cameras_run_concurrently_each_with_its_own_health(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok", 1: "ok"}
    put(c, "CAM-03", source_type="local_device", source_url="0")
    put(c, "CAM-04", source_type="local_device", source_url="1")
    assert wait_for(lambda: hp(c, "CAM-03")["health_state"] == "healthy" and hp(c, "CAM-04")["health_state"] == "healthy")
    assert fake_usb.active == {0, 1}
    for code in ("CAM-03", "CAM-04"):
        st = cam(c, code)
        assert st["source_state"] == "LIVE" and st["last_frame_at"].endswith("Z") and st["last_error"] is None
    assert live.manager.running(cam(c, "CAM-03")["id"]) and live.manager.running(cam(c, "CAM-04")["id"])
    assert len(live.manager.workers) == 2  # exactly one worker per camera


def test_one_cameras_failure_never_stops_the_other_and_it_recovers(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok", 1: "ok"}
    put(c, "CAM-03", source_type="local_device", source_url="0")
    put(c, "CAM-04", source_type="local_device", source_url="1")
    assert wait_for(lambda: hp(c, "CAM-03")["health_state"] == "healthy" and hp(c, "CAM-04")["health_state"] == "healthy")
    fake_usb.modes[1] = "drop"  # camera 4 is unplugged
    bad = wait_for(lambda: (h := hp(c, "CAM-04"))["reconnect"]["attempts_since_loss"] >= 2 and h)
    assert bad and bad["health_state"] == "reconnecting" and bad["last_error"]
    assert cam(c, "CAM-04")["source_state"] == "DISCONNECTED" and 1 not in fake_usb.active  # device released after the loss
    t0 = hp(c, "CAM-03")["last_frame_at"]
    assert wait_for(lambda: hp(c, "CAM-03")["last_frame_at"] != t0)  # camera 3 keeps delivering frames
    assert hp(c, "CAM-03")["health_state"] == "healthy" and cam(c, "CAM-03")["source_state"] == "LIVE"
    events = c.get("/api/events?outcome=technical&limit=50").json()
    assert any(e["camera"]["code"] == "CAM-04" and "disconnected" in e["detail"].lower() for e in events)
    assert not any(e["camera"]["code"] == "CAM-03" for e in events)  # no technical event for the healthy camera
    fake_usb.modes[1] = "ok"  # plugged back in
    back = wait_for(lambda: (h := hp(c, "CAM-04"))["health_state"] == "healthy" and h)
    assert back and back["reconnect"]["successful_reconnects"] == 1 and cam(c, "CAM-04")["source_state"] == "LIVE"


def test_missing_device_gives_a_clear_error_and_does_not_affect_others(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok"}  # device 3 does not exist
    put(c, "CAM-03", source_type="local_device", source_url="0")
    put(c, "CAM-04", source_type="local_device", source_url="3")
    h = wait_for(lambda: (x := hp(c, "CAM-04"))["last_error"] and x)
    assert h and "device 3 could not be opened" in h["last_error"] and "in use by another program" in h["last_error"]
    assert cam(c, "CAM-04")["source_state"] == "DISCONNECTED" and h["last_frame_at"] is None
    assert wait_for(lambda: hp(c, "CAM-03")["health_state"] == "healthy")


def test_device_in_use_by_another_program_is_reported_then_reconnects_when_freed(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok"}
    fake_usb.held_elsewhere = {0}
    put(c, "CAM-03", source_type="local_device", source_url="0")
    h = wait_for(lambda: (x := hp(c, "CAM-03"))["reconnect"]["attempts_since_loss"] >= 2 and x)
    assert h and "could not be opened" in h["last_error"] and h["health_state"] == "reconnecting"
    fake_usb.held_elsewhere = set()  # the other program lets go
    assert wait_for(lambda: hp(c, "CAM-03")["health_state"] == "healthy")


def test_a_device_is_never_opened_twice_and_conflicting_assignments_are_refused(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok"}
    put(c, "CAM-03", source_type="local_device", source_url="0")
    assert wait_for(lambda: hp(c, "CAM-03")["health_state"] == "healthy")
    with dbm.session_factory(system=True) as s:  # bypass the API: a second camera pointed at the same device
        row = s.query(dbm.Camera).filter_by(code="CAM-04").one()
        row.source_type, row.source_url_enc, row.status = "local_device", dbm_encrypt("0"), "offline"
        s.commit()
    live.manager.sync()
    h = wait_for(lambda: (x := hp(c, "CAM-04"))["last_error"] and x)
    assert h and "already assigned to camera CAM-03" in h["last_error"] and h["health_state"] != "healthy"
    assert not live.manager.running(cam(c, "CAM-04")["id"]) and live.manager.running(cam(c, "CAM-03")["id"])
    assert len(live.manager.workers) == 1 and fake_usb.active == {0}
    assert hp(c, "CAM-03")["health_state"] == "healthy"  # the first camera is untouched
    live.manager.sync()  # repeated syncs never create duplicate workers
    live.manager.sync()
    assert len(live.manager.workers) == 1 and fake_usb.open_log.count(0) == 1


def dbm_encrypt(text):
    from app import crypto
    return crypto.encrypt_text(text)


def test_device_is_released_when_the_camera_is_reconfigured_and_can_be_reused(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok"}
    put(c, "CAM-03", source_type="local_device", source_url="0")
    assert wait_for(lambda: fake_usb.active == {0})
    assert put(c, "CAM-03", source_type="simulated").status_code == 200  # stops the worker
    assert wait_for(lambda: fake_usb.active == set()) and live.manager.devices == {}
    put(c, "CAM-04", source_type="local_device", source_url="0")  # now free for another camera
    assert wait_for(lambda: hp(c, "CAM-04")["health_state"] == "healthy") and fake_usb.active == {0}


def test_stopping_all_workers_releases_every_device(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok", 1: "ok"}
    put(c, "CAM-03", source_type="local_device", source_url="0")
    put(c, "CAM-04", source_type="local_device", source_url="1")
    assert wait_for(lambda: fake_usb.active == {0, 1})
    live.manager.stop_all()
    assert fake_usb.active == set() and live.manager.devices == {} and live.manager.workers == {}


def test_probe_lists_only_devices_that_really_open_and_skips_claimed_ones(live_client, fake_usb):
    c = live_client
    fake_usb.modes = {0: "ok", 1: "ok"}
    put(c, "CAM-03", source_type="local_device", source_url="1")
    assert wait_for(lambda: hp(c, "CAM-03")["health_state"] == "healthy")
    opens_before = fake_usb.open_log.count(1)
    out = c.get("/api/cameras/local-devices", params={"max_index": 3}).json()
    by = {d["index"]: d for d in out["devices"]}
    assert by[0]["available"] is True and by[0]["width"] == 160
    assert by[1]["available"] is None and by[1]["in_use_by"] == "CAM-03"  # not touched while a worker holds it
    assert by[2]["available"] is False and by[3]["available"] is False  # nothing is invented
    assert fake_usb.open_log.count(1) == opens_before
    assert "hardware" in out["note"]
    assert any(a["action"] == "local camera devices probed" for a in c.get("/api/audit?limit=100").json())


def test_browser_webcam_slot_still_works(client):
    r = put(client, "CAM-05", status="online")
    assert r.status_code == 200 and r.json()["source_type"] == "webcam" and r.json()["source_state"] == "LIVE"
    assert put(client, "CAM-05", status="offline").json()["source_state"] == "DISCONNECTED"


# ------------------------------------------------------------------ camera wall / dashboard data
def test_camera_wall_card_fields(client, lena):
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena))
    ev = client.post("/api/recognize", data={"camera_id": cam(client, "CAM-02")["id"], "input_source": "live"}, files=img("f.jpg", lena)).json()
    c = cam(client, "CAM-02")
    assert (c["code"], c["name"], c["district"], c["branch"]["name"]) == ("CAM-02", "East Corridor", "Cabdicasiis", "Hillcrest Campus")
    assert c["source_state"] == "VIDEO DEMO" and c["last_frame_at"] is None  # generated footage has no connection facts
    assert c["last_event"]["id"] == ev["event"]["id"] and c["last_event"]["ts"].endswith("Z")
    assert c["last_event"]["camera"]["district"] == "Cabdicasiis"


# ------------------------------------------------------------------ alert filters
@pytest.fixture
def two_people(client, lena, messi, relaxed_gates, monkeypatch):
    monkeypatch.setattr(settings, "unknown_face_alerts", True)
    big = cv2.imencode(".jpg", cv2.resize(cv2.imdecode(np.frombuffer(messi, np.uint8), 1), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))[1].tobytes()
    assert client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena)).status_code == 200
    assert client.post(f"/api/students/{student(client, 'DEMO-2001')['id']}/enroll", files=img("a.jpg", big)).status_code == 200
    return lena, big


def shot(c, code, data):
    return c.post("/api/recognize", data={"camera_id": cam(c, code)["id"], "input_source": "live"}, files=img("f.jpg", data)).json()


def test_alert_filters_combine_and_return_correct_results(client, two_people, monkeypatch):
    lena, big = two_people
    a = shot(client, "CAM-01", lena)["alert_id"]            # DEMO-1001 at home: recognition, Hodan, Riverside
    b = shot(client, "CAM-02", lena)["alert_id"]            # DEMO-1001 away: cross_branch, Cabdicasiis, Hillcrest
    cc = shot(client, "CAM-03", big)["alert_id"]            # DEMO-2001 (Hillcrest) at Lakeview/Wadajir: cross_branch
    d = shot(client, "CAM-02", big)["alert_id"]             # DEMO-2001 at home: recognition, Cabdicasiis, Hillcrest
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/rules", json={
        "name": "Gate watch", "kind": "watch_site", "camera_id": cam(client, "CAM-04")["id"], "priority": "high"})
    e = shot(client, "CAM-04", lena)["alert_id"]            # rule_match at CAM-04 / Yaaqshiid / Riverside
    client.post(f"/api/students/{student(client, 'DEMO-2001')['id']}/status", json={"status": "inactive"})
    f = shot(client, "CAM-05", big)
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "online"})
    f = shot(client, "CAM-05", big)["alert_id"]             # nobody eligible matches: unidentified (review item, admin enabled)
    assert f
    mine = {a, b, cc, d, e, f}  # the seeded sample alerts also exist; the checks below look at the alerts made here
    ids = lambda **p: sorted(x["id"] for x in client.get("/api/alerts", params=p).json() if x["id"] in mine)
    p1, p2 = student(client, "DEMO-1001")["id"], student(client, "DEMO-2001")["id"]
    assert ids() == sorted([a, b, cc, d, e, f])
    assert ids(camera_id=cam(client, "CAM-02")["id"]) == sorted([b, d])
    assert ids(district="Cabdicasiis") == sorted([b, d]) and ids(district="Wadajir") == [cc] and ids(district="Hodan") == [a]
    assert ids(student_id=p1) == sorted([a, b, e]) and ids(student_id=p2) == sorted([cc, d])
    assert ids(kind="cross_branch") == sorted([b, cc]) and ids(kind="recognition") == sorted([a, d])
    assert ids(kind="rule_match") == [e] and ids(kind="unrecognized") == [f]
    hill = next(x["id"] for x in client.get("/api/branches").json() if x["name"] == "Hillcrest Campus")
    assert ids(branch_id=hill) == sorted([b, d])
    assert ids(status="pending") == sorted([a, b, cc, d, e, f])
    # combinations narrow results (AND)
    assert ids(student_id=p1, district="Cabdicasiis") == [b]
    assert ids(student_id=p1, kind="cross_branch", camera_id=cam(client, "CAM-02")["id"]) == [b]
    assert ids(district="Cabdicasiis", kind="recognition") == [d]
    assert ids(student_id=p2, district="Hodan") == [] and ids(kind="rule_match", district="Hodan") == []
    client.post(f"/api/alerts/{b}/review", json={"action": "acknowledge"})
    assert ids(status="acknowledged", district="Cabdicasiis") == [b] and ids(status="pending", district="Cabdicasiis") == [d]
    today = service.iso(dbm.utcnow())[:10]
    assert ids(date_from=today, date_to=today, district="Cabdicasiis") == sorted([b, d]) and ids(date_from="2999-01-01") == []
    assert client.get("/api/alerts", params={"kind": "bogus"}).status_code == 422
    assert client.get("/api/alerts", params={"date_from": "bad"}).status_code == 400
    # every result carries the full context
    row = next(x for x in client.get("/api/alerts", params={"district": "Wadajir"}).json())
    assert row["event"]["camera"]["district"] == "Wadajir" and row["event"]["observed_branch"]["name"] == "Lakeview Campus"
    assert row["event"]["student"]["full_name"] == "Noah Lindqvist" and row["event"]["ts"].endswith("Z")


def test_alert_filters_respect_roles_and_tenant_boundaries(client, client_b, tenants, two_people):  # noqa: F811
    lena, _ = two_people
    mine = shot(client, "CAM-01", lena)["alert_id"]
    with TestClient(app) as rv:  # reviewers use the same page and see the same alerts, nothing more
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert mine in [x["id"] for x in rv.get("/api/alerts", params={"district": "Hodan"}).json()]
    with TestClient(app) as anon:
        assert anon.get("/api/alerts", params={"district": "Hodan"}).status_code == 401
    # another organization's ids, as filters, return nothing of theirs
    for params in ({"student_id": tenants["student"]}, {"camera_id": tenants["camera"]}, {"branch_id": tenants["branch"]}):
        assert client.get("/api/alerts", params=params).json() == []
    assert all("B Person" not in str(x) for x in client.get("/api/alerts").json())
    theirs = client_b.get("/api/alerts", params={"student_id": tenants["student"]}).json()
    assert [x["id"] for x in theirs] == [tenants["alert"]]  # B still sees its own
    assert client_b.get("/api/alerts", params={"student_id": student(client, "DEMO-1001")["id"]}).json() == []
    assert mine not in [x["id"] for x in client_b.get("/api/alerts").json()]


# ------------------------------------------------------------------ timestamps and timezone
def test_stored_utc_timestamps_are_not_reinterpreted_and_zone_is_reported(client, lena, monkeypatch):
    client.post(f"/api/students/{student(client, 'DEMO-1001')['id']}/enroll", files=img("a.jpg", lena))
    res = shot(client, "CAM-02", lena)
    from datetime import datetime
    fixed = datetime(2026, 10, 25, 6, 30, 15)  # a known stored UTC instant
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, res["event"]["id"]).ts = fixed
        s.commit()
    expect = "2026-10-25T06:30:15Z"
    assert next(e for e in client.get("/api/events?limit=100").json() if e["id"] == res["event"]["id"])["ts"] == expect
    assert next(a for a in client.get("/api/alerts").json() if a["id"] == res["alert_id"])["event"]["ts"] == expect
    hist = client.get("/api/person-history").json()
    assert next(i for i in hist["items"] if i["event_id"] == res["event"]["id"])["ts"] == expect and "UTC" in hist["timezone"]
    assert client.get("/api/config").json()["timezone"] == "Africa/Mogadishu"  # the configured default display zone (UTC+3)
    monkeypatch.setattr(settings, "display_timezone", "Asia/Dubai")
    assert client.get("/api/config").json()["timezone"] == "Asia/Dubai"
    assert next(e for e in client.get("/api/events?limit=100").json() if e["id"] == res["event"]["id"])["ts"] == expect  # data unchanged
    monkeypatch.setattr(settings, "display_timezone", "Not/AZone")
    assert client.get("/api/config").json()["timezone"] == "UTC"  # an invalid zone falls back loudly to UTC, not silently to local



# ------------------------------------------------------------------ camera pictures without endless connections
def test_camera_frame_endpoint_returns_one_jpeg_and_needs_login(client):
    for code in ("CAM-01", "CAM-04"):
        r = client.get(f"/api/cameras/{cam(client, code)['id']}/frame")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
        assert r.headers["cache-control"] == "no-store"  # a stale frame must never be reused
    put(client, "CAM-04", source_type="none")
    assert client.get(f"/api/cameras/{cam(client, 'CAM-04')['id']}/frame").status_code == 404  # no generated stand-in picture for a camera without a source
    assert client.get(f"/api/cameras/{cam(client, 'CAM-05')['id']}/frame").status_code == 404  # browser webcam: no server frames
    assert client.get("/api/cameras/99999/frame").status_code == 404
    with TestClient(app) as anon:
        assert anon.get(f"/api/cameras/{cam(client, 'CAM-01')['id']}/frame").status_code == 401
    with TestClient(app) as rv:  # reviewers may watch the wall
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert rv.get(f"/api/cameras/{cam(client, 'CAM-01')['id']}/frame").status_code == 200


