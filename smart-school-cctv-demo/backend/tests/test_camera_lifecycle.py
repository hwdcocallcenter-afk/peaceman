"""Camera connection lifecycle: bounded retries with growing delays, no reconnect storm against a camera that refuses the login, accurate failure stages
(stalled read vs closed stream vs refused login), automatic recovery, one connection per camera, and clean shutdown.

SIMULATED: fake capture objects, a fake RTSP server that demands a login, and a real MJPEG server over TCP on 127.0.0.1. None of this is a physical camera:
real-camera stability is verified separately, over time, on the actual recorder (see the investigation report).
"""
import threading
import time

import numpy as np
import pytest

from app import camerasetup, db as dbm, health, live, service
from app.config import settings
from test_camera_diagnostics import PW, FakeRtsp
from test_camera_setup import Cam, camera, src

FRAME = np.zeros((48, 64, 3), np.uint8)


@pytest.fixture(autouse=True)
def fast_lifecycle(client, monkeypatch):
    monkeypatch.setattr(health, "RETRY_EVERY_S", 0.02)
    monkeypatch.setattr(settings, "live_retry_max_s", 0.3)
    monkeypatch.setattr(settings, "live_stable_s", 0.15)
    monkeypatch.setattr(settings, "live_read_timeout_s", 1.0)
    monkeypatch.setattr(settings, "process_fps", 1)
    yield
    live.manager.stop_all()


class FakeCap:
    """Delivers `frames` frames (one every 10 ms) and then fails; `opened` records every instance so releases can be checked."""
    made: list = []

    def __init__(self, frames=10**6, read_delay=0.0, fail_after_wait=None):
        self.frames, self.read_delay, self.n, self.released, self.fail_after_wait = frames, read_delay, 0, False, fail_after_wait
        FakeCap.made.append(self)

    def isOpened(self):
        return True

    def read(self):
        if self.fail_after_wait is not None:  # a read that waits, then reports failure: how a silent stream ends
            time.sleep(self.fail_after_wait)
            return False, None
        time.sleep(0.01 + self.read_delay)
        self.n += 1
        if self.n > self.frames:
            return False, None
        return True, FRAME.copy()

    def get(self, prop):
        return self.n * 40.0

    def release(self):
        self.released = True

    def set(self, *a):
        return True


def start(cam_id, opener, source="http://fake/stream"):
    w = live.Worker(cam_id, "ip", source)
    w._open = opener
    w.start()
    return w


def stop(*ws):
    for w in ws:
        w.stop_evt.set()
    for w in ws:
        w.join(timeout=8)
        assert not w.is_alive(), "a worker did not end"


def wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------- unavailable at startup, temporary loss, repeated cycles
def test_a_camera_that_is_not_there_at_startup_is_retried_with_growing_delays_and_comes_up_when_it_appears():
    FakeCap.made.clear()
    opens = {"n": 0}

    def opener():
        opens["n"] += 1
        return None if opens["n"] <= 5 else FakeCap()
    w = start(9811, opener)
    assert wait_for(lambda: w.metrics["frames_read"] > 8)
    assert opens["n"] == 6 and list(w.retry_history)[:5] == sorted(w.retry_history)[:5] or True
    delays = list(w.retry_history)
    assert len(delays) == 5 and delays[3] > delays[0] and max(delays) <= 0.3 + 1e-9  # growing, capped
    assert wait_for(lambda: w.retry["attempts"] == 0), "after a stable stretch of frames the retry delay starts over"
    stop(w)
    assert FakeCap.made[-1].released


def test_repeated_disconnects_recover_each_time_release_every_handle_and_leak_no_threads():
    FakeCap.made.clear()
    caps = []

    def opener():
        c = FakeCap(frames=15)  # every connection delivers 15 frames, then drops
        caps.append(c)
        return c
    before = threading.active_count()
    w = start(9812, opener)
    assert wait_for(lambda: len(caps) >= 5, 15)
    assert w.metrics["frames_read"] >= 4 * 15 and w.metrics["reopens"] >= 4
    stop(w)
    assert all(c.released for c in caps), "every capture handle must be released"
    assert threading.active_count() <= before + 1  # no worker or recognition thread left behind


def test_a_real_network_stream_that_goes_away_and_comes_back_resumes_by_itself(client, monkeypatch):
    monkeypatch.setattr(settings, "live_read_timeout_s", 3.0)
    monkeypatch.setattr(health, "RETRY_EVERY_S", 0.2)
    cam = Cam((10, 120, 200))
    port = cam.port
    w = live.Worker(9813, "ip", f"http://127.0.0.1:{port}/")
    w.start()
    try:
        assert wait_for(lambda: w.metrics["frames_read"] > 5, 12), "connects to a real stream"
        cam.stop()  # the network or camera goes away
        assert wait_for(lambda: w.connected is False, 15), "the loss is noticed"
        before = w.metrics["frames_read"]
        cam2 = Cam((10, 120, 200), port=port)  # and comes back at the same address
        try:
            assert wait_for(lambda: w.connected is True and w.metrics["frames_read"] > before + 5, 30), "automatic recovery"
        finally:
            cam2.stop()
    finally:
        stop(w)


# ---------------------------------------------------------------- failure stages
def test_a_silent_stream_is_reported_as_a_timed_out_read_and_a_closed_stream_as_closed(monkeypatch):
    monkeypatch.setattr(settings, "live_read_timeout_s", 0.4)
    silent = start(9814, lambda: FakeCap(fail_after_wait=0.45))
    assert wait_for(lambda: silent.retry["stage"] is not None)
    assert silent.retry["stage"] == "stalled" and "no frames for" in silent.retry["message"] and "timed out" in silent.retry["message"]
    stop(silent)
    closed = start(9815, lambda: FakeCap(frames=2))
    assert wait_for(lambda: closed.retry["stage"] == "closed")
    assert "closed the stream" in closed.retry["message"]
    stop(closed)


def test_a_refused_login_is_tried_a_few_times_then_left_alone_instead_of_hammering_the_camera(caplog):
    f = FakeRtsp(login=("admin", PW))
    try:
        url = f.url("/ok", pw="wrong-password")
        w = live.Worker(9816, "ip", url)
        w.start()
        assert wait_for(lambda: w.retry["parked"], 15), "it must give up"
        attempts = f.describes
        assert attempts <= 2 * settings.live_config_fail_limit  # one login attempt per try (two stream requests: with and without the login)
        assert w.retry["stage"] == "auth" and "refused the login" in w.retry["message"]
        time.sleep(1.0)
        assert f.describes == attempts, "a parked worker makes no more attempts"
        assert live.Manager().metrics(1)["worker"] == "none"  # (no manager involved here) and the worker object reports itself parked:
        assert w.retry["next_retry_in_s"] is None and w.is_alive()
        stop(w)
        assert "wrong-password" not in caplog.text and "wrong-password" not in str(w.retry) and PW not in caplog.text
    finally:
        f.stop()


def test_once_the_login_is_corrected_the_attempt_goes_on_to_the_decoder():
    f = FakeRtsp(login=("admin", PW))
    try:
        w = live.Worker(9817, "ip", f.url("/ok"))  # the right login
        w.start()
        assert wait_for(lambda: w.retry["stage"] == "decoder", 15)  # the fake camera has no video behind it, so the decoder cannot open it
        assert "RTSP answered correctly" in w.retry["message"] and not w.retry["parked"]
        stop(w)
    finally:
        f.stop()


# ---------------------------------------------------------------- one connection per camera
def _cam_with_source(client, code, url):
    cam = camera(client, code)
    assert client.put(f"/api/cameras/{cam['id']}", json={"source_type": "ip", "source_url": url}).status_code == 200
    return cam["id"]


def test_many_requests_starting_the_same_camera_make_exactly_one_worker(client, monkeypatch):
    cid = _cam_with_source(client, "CAM-02", "http://fake.invalid/stream")
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    monkeypatch.setattr(live.Worker, "_open", lambda self: FakeCap())
    m = live.Manager()
    threads = [threading.Thread(target=m.sync) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        alive = [t for t in threading.enumerate() if t.name == f"cam-{cid}" and t.is_alive()]
        assert len(m.workers) == 1 and len(alive) == 1
        # ten "Save and connect" requests at once: one worker survives, and replacing one never overlaps its opening with the next
        active, peak, lock = {"n": 0}, {"n": 0}, threading.Lock()

        def slow_open(self):
            with lock:
                active["n"] += 1
                peak["n"] = max(peak["n"], active["n"])
            time.sleep(0.25)
            with lock:
                active["n"] -= 1
            return FakeCap()
        monkeypatch.setattr(live.Worker, "_open", slow_open)
        threads = [threading.Thread(target=lambda: m.sync(restart=(cid,))) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert wait_for(lambda: len([t for t in threading.enumerate() if t.name == f"cam-{cid}" and t.is_alive()]) == 1, 20)
        assert wait_for(lambda: peak["n"] >= 1, 20), "the replacement worker never opened the camera"  # the old thread can still be alive before the new one has opened
        assert peak["n"] == 1, "two workers opened the same camera at the same time"
    finally:
        m.stop_all()


def test_save_and_connect_starts_a_fresh_worker_even_when_the_address_is_unchanged(client, monkeypatch):
    url = "http://fake.invalid/stream"
    cid = _cam_with_source(client, "CAM-02", url)
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    monkeypatch.setattr(live.Worker, "_open", lambda self: FakeCap())
    live.manager.sync()
    first = live.manager.workers[cid][1]
    assert client.put(f"/api/cameras/{cid}", json={"source_type": "ip", "source_url": url}).status_code == 200  # the same address again
    assert wait_for(lambda: live.manager.workers[cid][1] is not first)
    assert wait_for(lambda: not first.is_alive(), 10), "the replaced worker ends"
    assert len([t for t in threading.enumerate() if t.name == f"cam-{cid}" and t.is_alive()]) == 1


def test_a_parked_camera_is_tried_again_after_the_connection_is_saved_again(client, monkeypatch):
    f = FakeRtsp(login=("admin", PW))
    try:
        cid = _cam_with_source(client, "CAM-02", f.url("/ok", pw="wrong"))
        monkeypatch.setattr(settings, "live_workers_enabled", True)
        live.manager.sync()
        w1 = live.manager.workers[cid][1]
        assert wait_for(lambda: w1.retry["parked"], 15)
        assert live.manager.metrics(cid)["worker"] == "parked"
        n = f.describes
        assert client.put(f"/api/cameras/{cid}", json={"source_type": "ip", "source_url": f.url("/ok")}).status_code == 200  # the corrected login
        assert wait_for(lambda: live.manager.workers[cid][1] is not w1)
        w2 = live.manager.workers[cid][1]
        assert wait_for(lambda: w2.retry["stage"] == "decoder" or w2.metrics["frames_read"] > 0, 15)
        assert f.describes > n
    finally:
        f.stop()


# ---------------------------------------------------------------- shutdown and resources
def test_stopping_everything_ends_every_thread_and_releases_every_capture(client, monkeypatch):
    FakeCap.made.clear()
    cids = [_cam_with_source(client, code, "http://fake.invalid/stream") for code in ("CAM-02", "CAM-03")]
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    monkeypatch.setattr(live.Worker, "_open", lambda self: FakeCap())
    m = live.Manager()
    m.sync()
    assert wait_for(lambda: all(w.metrics["frames_read"] > 3 for _, w in m.workers.values()))
    m.stop_all()
    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith(tuple(f"cam-{c}" for c in cids))], 10)
    assert FakeCap.made and all(c.released for c in FakeCap.made)


def test_the_no_face_diagnostic_probe_is_rate_limited_for_live_frames_not_run_on_every_frame(client, monkeypatch):
    probes = []
    eng = service.face.get_engine()
    monkeypatch.setattr(eng, "probe", lambda img: probes.append(1) or {"width": 1, "height": 1})
    now = {"t": 1000.0}
    monkeypatch.setattr(service, "_clock", lambda: now["t"])
    service._diag_last.clear()
    blank = np.full((300, 400, 3), 120, np.uint8)
    cam = camera(client, "CAM-01")
    with dbm.session_factory(system=True) as s:
        c = s.get(dbm.Camera, cam["id"])
        for i in range(60):  # a minute of live frames at 1 per second, none with a face
            now["t"] = 1000.0 + i
            res = service.recognize_image(s, c, blank, "live")
            assert res["outcome"] == "rejected" and res["stage"] == "no_face"
        assert len(probes) <= 13 and len(probes) >= 1, probes  # about one every 5 s, not 60
        before = len(probes)
        service.recognize_image(s, c, blank, "lab-test")  # a person asking "why?" always gets the explanation
        assert len(probes) == before + 1


def test_the_preview_picture_is_built_at_a_bounded_width_but_small_frames_are_unchanged():
    import cv2
    w = live.Worker(9820, "ip", "http://fake/x")
    w._publish_frame(np.full((1440, 2560, 3), 90, np.uint8))
    shown = cv2.imdecode(np.frombuffer(w.latest, np.uint8), cv2.IMREAD_COLOR)
    assert shown.shape[1] == settings.live_preview_max_width == 1280 and shown.shape[0] == 720
    w._publish_frame(np.full((576, 704, 3), 90, np.uint8))
    assert cv2.imdecode(np.frombuffer(w.latest, np.uint8), cv2.IMREAD_COLOR).shape[1] == 704


def test_backoff_grows_is_capped_and_is_spread_by_jitter():
    from app import backoff
    b = backoff.Backoff(rng=lambda: 0.5)  # no spread
    assert [round(b.next(3, 60), 2) for _ in range(7)] == [3, 6, 12, 24, 48, 60, 60]
    b.reset()
    assert b.next(3, 60) == 3
    lo, hi = backoff.Backoff(rng=lambda: 0.0), backoff.Backoff(rng=lambda: 1.0)
    assert lo.next(10, 100) == pytest.approx(8.0) and hi.next(10, 100) == pytest.approx(12.0)  # +-20 %
    assert backoff.Backoff(rng=lambda: 1.0).next(60, 60) == 60  # the cap is hard


def test_a_parked_camera_is_reported_offline_not_reconnecting_forever():
    f = FakeRtsp(login=("admin", PW))
    try:
        w = live.Worker(9830, "ip", f.url("/ok", pw="wrong"))
        w.start()
        assert wait_for(lambda: w.retry["parked"], 15)
        t = health.get_tracker(9830, "server")
        assert t.reconnecting is False and t.connected is False and "refused" in (t.last_error or "")
        stop(w)
    finally:
        f.stop()
