"""Phase 3: camera health. Metrics come from real observations: fake clocks for arithmetic, a local MJPEG test
server (synthetic frames over HTTP) for stream loss / reconnection. None of this is a physical camera test."""
import socket
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app import db as dbm
from app import health, simulated
from app.config import settings
from app.main import app
from conftest import img


def camera(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def hp(c, code):
    return next(x for x in c.get("/api/cameras/health").json() if x["code"] == code)


@pytest.fixture
def clock(monkeypatch):
    t = {"now": time.time()}
    monkeypatch.setattr(health, "clock", lambda: t["now"])
    health.reset_all_trackers()
    yield t
    health.reset_all_trackers()


# ---- arithmetic with a controlled clock
def advance(clock, h, seconds, step=5):
    """Move the fake clock forward, observing every `step` seconds like a running worker would."""
    for _ in range(int(seconds // step)):
        clock["now"] += step
        h.tick()


def test_uptime_is_observed_up_over_observed_and_ignores_unobserved_gaps(client, clock):
    cid = camera(client, "CAM-04")["id"]
    h = health.get_tracker(cid, "server")
    h.on_connected()
    advance(clock, h, 60)                       # 60 s observed, connected
    h.on_lost("stream ended or frame read failed")
    advance(clock, h, 40)                       # 40 s observed, down
    clock["now"] += 500                         # monitor not running / not observed: must count as neither
    h.tick()
    up = h.uptime()
    assert up["observed_seconds"] == 100.0 and up["percent"] == 60.0 and up["window_hours"] == settings.health_window_hours
    h.flush()
    health.reset_all_trackers()                 # a fresh tracker (like after a restart) reloads persisted facts
    h2 = health.get_tracker(cid, "server")
    assert h2.uptime()["percent"] == 60.0 and h2.last_error == "stream ended or frame read failed"
    assert h2.total_failures == 1 and h2.connected is False


def test_uptime_window_excludes_old_buckets(client, clock):
    cid = camera(client, "CAM-04")["id"]
    with dbm.session_factory(system=True) as s:
        old = dbm.utcnow() - timedelta(hours=settings.health_window_hours + 5)
        s.add(dbm.CameraHealthBucket(camera_id=cid, hour_start=old.replace(minute=0, second=0, microsecond=0), observed_s=3600, up_s=0))
        s.commit()
    h = health.get_tracker(cid, "server")
    assert h.uptime() == {"window_hours": settings.health_window_hours, "observed_seconds": 0.0, "percent": None}
    h.on_connected()
    advance(clock, h, 30)
    assert h.uptime()["percent"] == 100.0  # the stale all-down hour is outside the window


def test_reconnect_counters_and_last_error(client, clock):
    h = health.get_tracker(camera(client, "CAM-04")["id"], "server")
    h.on_attempt_failed("source could not be opened")
    h.on_attempt_failed("source could not be opened")
    assert h.failed_attempts == 2 and h.reconnecting and not h.connected and h.total_failures == 2
    assert h.on_connected() is True            # recovery after a loss
    assert h.failed_attempts == 0 and h.total_reconnects == 1 and h.connected and not h.reconnecting
    assert h.on_connected() is False           # a repeat call is not a second recovery
    assert h.total_reconnects == 1
    assert h.last_error == "source could not be opened" and h.last_error_at


# ---- nothing fabricated
def test_never_observed_camera_reports_no_metrics(client):
    h = hp(client, "CAM-05")                    # browser webcam slot, never started
    assert h["health_state"] == "not_monitored" and h["last_frame_at"] is None and h["last_connected_at"] is None
    assert h["uptime"]["percent"] is None and h["uptime"]["observed_seconds"] == 0
    assert h["last_error"] is None and h["reconnect"]["successful_reconnects"] == 0


def test_simulated_footage_has_no_health_metrics_and_is_not_live(client):
    for code in ("CAM-01", "CAM-02", "CAM-03", "CAM-04"):
        h = hp(client, code)
        assert h["health_state"] == "demo" and h["metrics"] is False and "uptime" not in h and "last_frame_at" not in h
        assert camera(client, code)["display_status"] == "VIDEO DEMO"


def test_health_endpoint_permissions(client):
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert rv.get("/api/cameras/health").status_code == 200
    with TestClient(app) as anon:
        assert anon.get("/api/cameras/health").status_code == 401


# ---- browser webcam heartbeats
def test_webcam_health_from_real_frames_and_stop(client, clock):
    cam = camera(client, "CAM-05")
    assert client.put(f"/api/cameras/{cam['id']}", json={"status": "online"}).json()["display_status"] == "LIVE"
    blank = cv2_blank()
    for _ in range(5):
        clock["now"] += 2
        client.post("/api/recognize", data={"camera_id": cam["id"], "input_source": "live"}, files=img("f.jpg", blank))
    h = hp(client, "CAM-05")
    assert h["health_state"] == "healthy" and h["last_frame_at"] and h["last_frame_age_seconds"] == 0.0
    assert h["uptime"]["percent"] == 100.0 and h["uptime"]["observed_seconds"] == 10.0  # connect + 5 frames, 2 s apart
    clock["now"] += 40                                                                   # frames stop arriving
    assert hp(client, "CAM-05")["health_state"] == "no_recent_frames"
    client.put(f"/api/cameras/{cam['id']}", json={"status": "offline"})
    h = hp(client, "CAM-05")
    assert h["health_state"] == "offline" and "webcam stopped" in h["last_error"] and h["last_disconnected_at"]
    assert h["last_technical_alert"] and "disconnected" in h["last_technical_alert"]["detail"].lower()
    assert camera(client, "CAM-05")["display_status"] == "OFFLINE"


def cv2_blank() -> bytes:
    import cv2
    import numpy as np
    return cv2.imencode(".jpg", np.full((240, 320, 3), 128, np.uint8))[1].tobytes()


# ---- stream loss and reconnection over a synthetic MJPEG source (protocol test, NOT a physical camera)
class MjpegServer:
    def __init__(self, port: int):
        alive = self.alive = threading.Event()
        alive.set()

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                try:
                    while alive.is_set():
                        f = simulated.render(1, "T", "test")
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(f) + f + b"\r\n")
                        time.sleep(0.1)
                except Exception:  # noqa: BLE001
                    pass

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.alive.clear()
        self.srv.shutdown()
        self.srv.server_close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(fn, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.5)


@pytest.fixture
def live_client(client, monkeypatch):
    from app import live
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    yield client
    live.manager.stop_all()


def test_stream_loss_then_reconnection_is_observed_and_reported(live_client):
    c, port = live_client, free_port()
    server = MjpegServer(port)
    cam = camera(c, "CAM-04")
    try:
        r = c.put(f"/api/cameras/{cam['id']}", json={"source_type": "ip", "source_url": f"http://127.0.0.1:{port}/stream"})
        assert r.status_code == 200 and "127.0.0.1" in r.json()["source_host"]
        healthy = wait_for(lambda: (h := hp(c, "CAM-04"))["health_state"] == "healthy" and h)
        assert healthy, hp(c, "CAM-04")
        assert healthy["last_frame_at"] and healthy["last_connected_at"] and healthy["monitor_running"]
        assert healthy["reconnect"]["state"] == "connected" and healthy["last_error"] is None
        assert camera(c, "CAM-04")["display_status"] == "LIVE"  # an IP source is a live source by type (cannot verify content)

        server.stop()                                           # ---- stream loss
        lost = wait_for(lambda: (h := hp(c, "CAM-04"))["reconnect"]["attempts_since_loss"] >= 2 and h)
        assert lost, hp(c, "CAM-04")                            # retried repeatedly, as observed by the worker
        assert lost["health_state"] == "reconnecting" and lost["connected"] is False
        assert lost["last_error"] and lost["last_error_at"] and lost["last_disconnected_at"]
        assert camera(c, "CAM-04")["display_status"] == "OFFLINE" and camera(c, "CAM-04")["status"] == "offline"
        events = c.get("/api/events?limit=50&outcome=technical").json()
        failure = next(e for e in events if e["camera"]["code"] == "CAM-04" and "disconnected" in e["detail"].lower())
        assert failure["student"] is None and failure["similarity"] is None  # technical alert, never an identity
        assert lost["last_technical_alert"]["event_id"] >= failure["id"]

        server = MjpegServer(port)                              # ---- stream returns
        back = wait_for(lambda: (h := hp(c, "CAM-04"))["health_state"] == "healthy" and h)
        assert back, hp(c, "CAM-04")
        assert back["reconnect"]["successful_reconnects"] == 1 and back["reconnect"]["attempts_since_loss"] == 0
        assert back["reconnect"]["total_failures"] >= 2 and back["last_error"]  # history of the outage is kept
        assert 0 < back["uptime"]["percent"] < 100 and back["uptime"]["observed_seconds"] > 0
        assert camera(c, "CAM-04")["display_status"] == "LIVE"
        events = c.get("/api/events?limit=50&outcome=technical").json()
        assert any("reconnected" in e["detail"].lower() for e in events if e["camera"]["code"] == "CAM-04")
        assert any("camera" in a["action"].lower() for a in c.get("/api/audit?limit=100").json())  # config change audited

        c.put(f"/api/cameras/{cam['id']}", json={"source_type": "simulated"})  # source change resets health history
        h = hp(c, "CAM-04")
        assert h["health_state"] == "demo" and h["metrics"] is False
        with dbm.session_factory(system=True) as s:
            assert s.get(dbm.CameraHealth, cam["id"]) is None
    finally:
        server.stop()


def test_video_demo_file_health_never_labelled_live(live_client, lena):
    import cv2
    import numpy as np
    c = live_client
    settings.demo_media_dir.mkdir(parents=True, exist_ok=True)
    vw = cv2.VideoWriter(str(settings.demo_media_dir / "d.avi"), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 240))
    for _ in range(20):
        vw.write(np.full((240, 320, 3), 100, np.uint8))
    vw.release()
    cam = camera(c, "CAM-04")
    c.put(f"/api/cameras/{cam['id']}", json={"source_type": "video_file", "source_url": "d.avi"})
    h = wait_for(lambda: (x := hp(c, "CAM-04"))["health_state"] == "healthy" and x)
    assert h and h["last_frame_at"] and h["source_type"] == "video_file"
    cam_now = camera(c, "CAM-04")
    assert cam_now["display_status"] == "VIDEO DEMO" and cam_now["is_live"] is False


def test_unreadable_source_reports_error_and_retries(live_client):
    c = live_client
    settings.demo_media_dir.mkdir(parents=True, exist_ok=True)
    (settings.demo_media_dir / "junk.avi").write_bytes(b"not a video")
    cam = camera(c, "CAM-04")
    c.put(f"/api/cameras/{cam['id']}", json={"source_type": "video_file", "source_url": "junk.avi"})
    h = wait_for(lambda: (x := hp(c, "CAM-04"))["reconnect"]["attempts_since_loss"] >= 2 and x)
    assert h and h["health_state"] == "reconnecting" and h["last_error"] and h["last_frame_at"] is None
    assert h["uptime"]["percent"] in (0.0, None) and camera(c, "CAM-04")["display_status"] == "OFFLINE"


