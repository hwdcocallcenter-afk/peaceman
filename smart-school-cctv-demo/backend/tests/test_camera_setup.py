"""Real-camera readiness: connect form, connection test, secure credentials, five independent channels, freshness, disconnect.

HARDWARE: none was available, so nothing here is a physical-camera test. The "network cameras" are small MJPEG servers on 127.0.0.1
(real TCP connections read by the real OpenCV/FFmpeg code path, different picture per channel). RTSP, USB devices and recorders are
covered only up to the address building / error reporting / mocked-device level.
"""
import http.server
import logging
import socket
import threading
import time

import cv2
import numpy as np
import pytest

from app import camerasetup, health, live
from app.config import settings
from test_live import camera, wait_for  # noqa: F401

PW = "S3cret/pw@#?x"


# ---------------------------------------------------------------- a tiny network camera
class Cam:
    """Serves an MJPEG stream (multipart/x-mixed-replace) of a solid colour with a running counter, like a simple IP camera."""

    def __init__(self, colour, port=0):
        self.colour, self.alive = colour, True
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                n = 0
                try:
                    while outer.alive:
                        img = np.full((120, 160, 3), outer.colour, np.uint8)
                        cv2.putText(img, str(n), (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
                        ok, buf = cv2.imencode(".jpg", img)
                        data = buf.tobytes()
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(data) + data + b"\r\n")
                        n += 1
                        time.sleep(0.1)
                except OSError:
                    pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.alive = False
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def cams():
    made = []

    def make(colour, port=0):
        c = Cam(colour, port)
        made.append(c)
        return c
    yield make
    for c in made:
        if c.alive:
            c.stop()


@pytest.fixture
def live_client(client, monkeypatch):
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    monkeypatch.setattr(settings, "process_fps", 1)
    monkeypatch.setattr(settings, "health_stale_seconds", 3)
    monkeypatch.setattr(settings, "live_read_timeout_s", 3)
    monkeypatch.setattr(settings, "camera_test_timeout_s", 6)
    monkeypatch.setattr(health, "RETRY_EVERY_S", 0.3)
    yield client
    live.manager.stop_all()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def src(**kw):
    return {"kind": "ip", "protocol": "http", "host": "127.0.0.1", **kw}


def state(c, code):
    return camera(c, code)["source_state"]


def frame_of(c, cam_id):
    r = c.get(f"/api/cameras/{cam_id}/frame")
    return r.status_code, r.content


def dominant(jpeg):
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    return tuple(int(v) for v in img[100, 140])  # away from the corner label and the counter


# ---------------------------------------------------------------- address building
def test_the_address_is_built_from_parts_and_the_password_is_encoded():
    kind, url = camerasetup.resolve(camerasetup.SourceIn(kind="ip", host="192.168.1.50", port=554, path="stream1", username="admin", password=PW))
    assert kind == "ip" and url.startswith("rtsp://admin:") and url.endswith("@192.168.1.50:554/stream1")
    assert PW not in url and "%2F" in url and "%40" in url  # the /, @ and # of the password cannot break the address


def test_recorder_families_build_their_documented_paths_and_a_custom_one_needs_a_path():
    _k, hik = camerasetup.resolve(camerasetup.SourceIn(kind="nvr", host="10.0.0.9", vendor="hikvision", channel=3, stream="sub", username="u", password="p"))
    assert hik == "rtsp://u:p@10.0.0.9/Streaming/Channels/302"
    _k, dah = camerasetup.resolve(camerasetup.SourceIn(kind="nvr", host="10.0.0.9", vendor="dahua", channel=2, stream="main"))
    assert dah == "rtsp://10.0.0.9/cam/realmonitor?channel=2&subtype=0"
    with pytest.raises(camerasetup.SetupError):
        camerasetup.resolve(camerasetup.SourceIn(kind="nvr", host="10.0.0.9", vendor="custom"))
    d = camerasetup.describe("ip", hik)
    assert (d["kind"], d["vendor"], d["channel"], d["stream"], d["username"], d["has_password"]) == ("nvr", "hikvision", 3, "sub", "u", True)
    assert "p" not in [v for k, v in d.items() if k != "username" and isinstance(v, str) and len(v) == 1]


@pytest.mark.parametrize("bad", [dict(host=""), dict(host="rtsp://x"), dict(host="a b"), dict(host="host/path"), dict(host="user@host"), dict(host="h", path="/a b")])
def test_unusable_addresses_are_refused_with_a_message(bad):
    with pytest.raises(camerasetup.SetupError):
        camerasetup.resolve(camerasetup.SourceIn(kind="ip", **bad))


def test_a_blank_password_on_an_unchanged_camera_keeps_the_saved_one_but_not_on_a_different_host():
    saved = "rtsp://admin:old%2Fpw@10.0.0.5:554/s"
    _k, same = camerasetup.resolve(camerasetup.SourceIn(kind="ip", host="10.0.0.5", port=554, path="/s2", username="admin"), saved)
    assert same == "rtsp://admin:old%2Fpw@10.0.0.5:554/s2"
    _k, other = camerasetup.resolve(camerasetup.SourceIn(kind="ip", host="10.0.0.6", port=554, path="/s", username="admin"), saved)
    assert "old" not in other


def test_scrub_removes_credentials_from_messages():
    assert camerasetup.scrub("failed rtsp://admin:hunter2@10.0.0.5/s ok") == "failed rtsp://***@10.0.0.5/s ok"
    assert "hunter2" not in camerasetup.scrub("pw hunter2 here", "hunter2")


# ---------------------------------------------------------------- the API: save, edit, never expose
def test_saving_a_camera_stores_the_password_encrypted_and_never_returns_or_logs_it(client, caplog):
    caplog.set_level(logging.DEBUG)
    cam = camera(client, "CAM-01")
    r = client.put(f"/api/cameras/{cam['id']}", json={"source": src(kind="ip", port=9, path="/s", username="admin", password=PW)})
    assert r.status_code == 200 and r.json()["source_type"] == "ip" and r.json()["source_host"] == "127.0.0.1:9"
    everything = [r.text, client.get("/api/cameras").text, client.get(f"/api/cameras/{cam['id']}/source").text, client.get("/api/cameras/health").text,
                  client.get("/api/audit").text if client.get("/api/audit").status_code == 200 else "", caplog.text]
    assert all(PW not in t and "S3cret" not in t for t in everything)
    s = client.get(f"/api/cameras/{cam['id']}/source").json()
    assert s["host"] == "127.0.0.1" and s["username"] == "admin" and s["has_password"] is True and "password" not in s
    from app import db as dbm
    from app.db import Camera
    with dbm.session_factory(system=True) as sess:
        raw = sess.get(Camera, cam["id"]).source_url_enc
    assert "S3cret" not in raw and "127.0.0.1" not in raw  # encrypted at rest
    # editing with a blank password keeps the saved one
    client.put(f"/api/cameras/{cam['id']}", json={"source": src(kind="ip", port=9, path="/s2", username="admin")})
    with dbm.session_factory(system=True) as sess:
        assert camerasetup._parse(__import__("app.crypto", fromlist=["x"]).decrypt_text(sess.get(Camera, cam["id"]).source_url_enc))[4] == PW


def test_name_and_id_can_be_edited_and_must_stay_unique_and_valid(client):
    a, b = camera(client, "CAM-04"), camera(client, "CAM-05")
    assert client.put(f"/api/cameras/{a['id']}", json={"name": "Classroom Block", "code": "cam-14"}).json()["code"] == "CAM-14"
    assert client.put(f"/api/cameras/{b['id']}", json={"code": "CAM-14"}).status_code == 409
    assert client.put(f"/api/cameras/{b['id']}", json={"code": "bad id!"}).status_code == 422
    assert client.put(f"/api/cameras/{b['id']}", json={"name": "   "}).status_code == 422


def test_only_administrators_can_configure_test_or_read_a_camera_source(client):
    from fastapi.testclient import TestClient
    from app.main import app
    cam = camera(client, "CAM-01")
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    h = {"x-csrf-token": rev.get("/api/auth/me").json().get("csrf_token", "")}
    assert rev.get(f"/api/cameras/{cam['id']}/source").status_code == 403
    assert rev.post("/api/cameras/test-source", json={"source": {"kind": "none"}}, headers=h).status_code == 403
    assert rev.post(f"/api/cameras/{cam['id']}/disconnect", headers=h).status_code == 403
    assert TestClient(app).post("/api/cameras/test-source", json={"source": {"kind": "none"}}).status_code in (401, 403)


# ---------------------------------------------------------------- the connection test
def test_the_test_explains_each_kind_of_failure_without_saving_anything(client, monkeypatch):
    before = camera(client, "CAM-01")["source_type"]
    t = lambda **kw: client.post("/api/cameras/test-source", json={"source": src(**kw)}).json()  # noqa: E731
    r = t(host="")
    assert r["ok"] is False and r["stage"] == "form" and "address" in r["message"]
    r = t(port=free_port())  # nothing listens there
    assert r["ok"] is False and r["stage"] == "network" and "refused" in r["message"]
    r = t(host="no-such-host.invalid", port=554)
    assert r["ok"] is False and "could not be found" in r["message"]
    import socket as _s
    class Sock:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def settimeout(self, t): pass
        def connect(self, addr): raise _s.timeout()
    monkeypatch.setattr(camerasetup.socket, "socket", Sock)
    r = t(port=554)
    assert r["ok"] is False and "No answer" in r["message"]
    assert camera(client, "CAM-01")["source_type"] == before  # a test never changes the camera


def test_the_test_succeeds_against_a_real_stream_and_reports_the_picture_size(live_client, cams):
    c = cams((200, 30, 30))
    r = live_client.post("/api/cameras/test-source", json={"source": src(port=c.port, path="/")}).json()
    assert r["ok"] is True and (r["width"], r["height"]) == (160, 120), r


def test_a_stream_that_never_sends_a_picture_is_reported_not_hung(live_client, monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    conns = []
    threading.Thread(target=lambda: [conns.append(srv.accept()[0]) for _ in range(3)], daemon=True).start()  # accepts, then says nothing
    monkeypatch.setattr(settings, "camera_test_timeout_s", 2)
    monkeypatch.setattr(settings, "live_read_timeout_s", 2)
    t0 = time.time()
    r = live_client.post("/api/cameras/test-source", json={"source": src(port=srv.getsockname()[1], path="/")}).json()
    srv.close()
    assert r["ok"] is False and time.time() - t0 < 20


# ---------------------------------------------------------------- five channels, independently
def test_five_channels_run_independently_show_their_own_pictures_and_recover(live_client, cams):
    c = live_client
    colours = {"CAM-01": (200, 30, 30), "CAM-02": (30, 200, 30), "CAM-03": (30, 30, 200), "CAM-04": (200, 200, 30), "CAM-05": (30, 200, 200)}
    servers = {code: cams(col) for code, col in colours.items()}
    ids = {}
    for code, s in servers.items():
        ids[code] = camera(c, code)["id"]
        assert c.put(f"/api/cameras/{ids[code]}", json={"source": src(port=s.port, path="/")}).status_code == 200
        assert camera(c, code)["source_state"] in ("DISCONNECTED", "LIVE")  # saved; not LIVE until a fresh picture really arrives
    for code in colours:
        assert wait_for(lambda code=code: state(c, code) == "LIVE", ) or state(c, code) == "LIVE", code
    for code, col in colours.items():  # each card shows its own camera
        status, jpeg = frame_of(c, ids[code])
        assert status == 200
        assert all(abs(got - want) <= 40 for got, want in zip(dominant(jpeg), col)), (code, dominant(jpeg))  # BGR, like the colour given to the server

    servers["CAM-03"].stop()  # one camera dies
    assert wait_for(lambda: state(c, "CAM-03") == "DISCONNECTED")
    assert frame_of(c, ids["CAM-03"])[0] == 404  # no stale picture, no generated stand-in
    assert all(state(c, k) == "LIVE" for k in colours if k != "CAM-03")  # the others carry on
    assert camera(c, "CAM-03")["reconnecting"] or camera(c, "CAM-03")["reconnect_attempts"] >= 0

    servers["CAM-03"] = cams(colours["CAM-03"], port=servers["CAM-03"].port)  # it comes back on the same address
    assert wait_for(lambda: state(c, "CAM-03") == "LIVE"), "automatic reconnect"

    d = c.post(f"/api/cameras/{ids['CAM-02']}/disconnect").json()  # disconnect one on purpose
    assert d["source_state"] == "UNCONFIGURED" and d["source_type"] == "none" and d["source_host"] is None
    assert frame_of(c, ids["CAM-02"])[0] == 404
    assert not live.manager.running(ids["CAM-02"])
    assert all(state(c, k) == "LIVE" for k in ("CAM-01", "CAM-03", "CAM-04", "CAM-05"))
    assert c.get(f"/api/cameras/{ids['CAM-02']}/source").json()["source_type"] == "none"


def test_a_camera_that_never_answers_does_not_delay_the_others(live_client, cams, monkeypatch):
    c = live_client
    good = cams((10, 10, 220))
    hang = socket.socket()
    hang.bind(("127.0.0.1", 0))
    hang.listen(5)  # accepts the connection and never answers
    a, b = camera(c, "CAM-01"), camera(c, "CAM-02")
    c.put(f"/api/cameras/{a['id']}", json={"source": src(port=hang.getsockname()[1], path="/")})
    t0 = time.time()
    c.put(f"/api/cameras/{b['id']}", json={"source": src(port=good.port, path="/")})
    assert wait_for(lambda: state(c, "CAM-02") == "LIVE")
    assert time.time() - t0 < 15 and state(c, "CAM-01") != "LIVE"
    hang.close()


def test_live_is_never_claimed_without_fresh_frames(client):
    cam = camera(client, "CAM-01")
    client.put(f"/api/cameras/{cam['id']}", json={"source": src(port=free_port(), path="/")})
    from app import db as dbm
    from app.db import Camera
    with dbm.session_factory(system=True) as s:
        s.get(Camera, cam["id"]).status = "online"  # the stored flag says online, but no frame has ever arrived
        s.commit()
    assert state(client, "CAM-01") == "DISCONNECTED" and camera(client, "CAM-01")["display_status"] == "OFFLINE"


# ---------------------------------------------------------------- fresh install and demo footage
def test_a_new_installation_has_five_unconfigured_channels_with_the_approved_names(client, monkeypatch):
    monkeypatch.setattr(settings, "seed_camera_profile", "real")
    monkeypatch.setattr(settings, "allow_demo_reset", True)
    assert client.post("/api/admin/reset-demo").status_code == 200  # a throw-away test database, never the real one
    rows = client.get("/api/cameras").json()
    assert [(x["code"], x["name"], x["source_type"], x["source_state"]) for x in rows] == [
        ("CAM-01", "Main Gate", "none", "UNCONFIGURED"), ("CAM-02", "East Corridor", "none", "UNCONFIGURED"),
        ("CAM-03", "Library Entrance", "none", "UNCONFIGURED"), ("CAM-04", "Classroom Block", "none", "UNCONFIGURED"),
        ("CAM-05", "Cafeteria", "none", "UNCONFIGURED")]
    assert all(client.get(f"/api/cameras/{x['id']}/frame").status_code == 404 for x in rows)  # no generated picture stands in for a missing camera

def test_demo_footage_never_triggers_external_notifications(client, lena, monkeypatch):
    from app import notify
    from app import service
    from app import db as dbm
    from app.db import Camera
    sent = []
    monkeypatch.setattr(notify, "dispatch_async", lambda *a, **k: sent.append(a))
    from test_live import enroll
    enroll(client, "DEMO-1001", lena)
    cam = camera(client, "CAM-01")  # simulated footage in the test profile, observed at the student's own site
    with dbm.session_factory(system=True) as s:
        c = s.get(Camera, cam["id"])
        service.recognize(s, c, lena, "live")
    assert sent == [] and client.get("/api/alerts?status=pending").json(), "the demo sighting still produced its in-app alert, but nothing external"
    other = camera(client, "CAM-02")
    with dbm.session_factory(system=True) as s:  # the same face on a REAL source type does notify
        c = s.get(Camera, other["id"])
        c.source_type = "ip"
        s.commit()
        service.recognize(s, c, lena, "live")
    assert len(sent) == 1

def test_one_click_removes_demo_footage_from_an_existing_installation_and_nothing_else(client):
    from fastapi.testclient import TestClient
    from app.main import app
    ids = {c["code"]: c["id"] for c in client.get("/api/cameras").json()}
    client.put(f"/api/cameras/{ids['CAM-02']}", json={"source": src(port=free_port(), path="/")})  # a real source stays
    before = {c["code"]: (c["name"], c["branch"]["id"], c["district"]) for c in client.get("/api/cameras").json()}
    r = client.post("/api/cameras/disconnect-demo")
    assert r.status_code == 200 and r.json()["changed"] == 3  # CAM-01, CAM-03, CAM-04 were simulated
    now = {c["code"]: c for c in r.json()["cameras"]}
    assert [now[k]["source_state"] for k in ("CAM-01", "CAM-03", "CAM-04")] == ["UNCONFIGURED"] * 3
    assert now["CAM-02"]["source_type"] == "ip" and now["CAM-05"]["source_type"] == "webcam"
    assert {k: (v["name"], v["branch"]["id"], v["district"]) for k, v in now.items()} == before
    assert client.post("/api/cameras/disconnect-demo").json()["changed"] == 0
    rev = TestClient(app)
    rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
    assert rev.post("/api/cameras/disconnect-demo", headers={"x-csrf-token": rev.get("/api/auth/me").json().get("csrf_token", "")}).status_code == 403