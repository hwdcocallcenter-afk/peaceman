"""Continuous monitoring pipeline: reading is separate from recognition, queues are bounded, recognition is capped, a stalled or dead worker is replaced,
and recorded-video analysis never produces live events or alerts. SIMULATED with fake cameras; a real 24-hour soak has not been run."""
import threading
import time

import numpy as np
import pytest
from sqlalchemy import func, select

from app import db as dbm
from app import health, live
from app.config import settings
from app.db import Alert, Event
from test_video_investigation import confirm_two, enroll, make_video, photos  # noqa: F401
from test_video_long_recordings import fast_checkpoints, make_job, run_direct  # noqa: F401

FRAME = np.zeros((48, 64, 3), np.uint8)


@pytest.fixture(autouse=True)
def _throwaway_database(client):
    """The workers record camera state in the database: give every test here its own temporary one (they otherwise only worked when an earlier test had set one up)."""
    yield


class FakeCap:
    """A camera that returns frames instantly; fail_at makes the n-th read fail (a dropped connection)."""

    def __init__(self, fail_at=None, delay=0.002):
        self.n, self.fail_at, self.delay, self.released = 0, fail_at, delay, False

    def isOpened(self):
        return True

    def read(self):
        time.sleep(self.delay)
        self.n += 1
        if self.fail_at and self.n == self.fail_at:
            return False, None
        return True, FRAME.copy()

    def release(self):
        self.released = True

    def set(self, *a):
        return True


def start(cam_id, cap_factory, process=None, kind="ip"):
    w = live.Worker(cam_id, kind, "http://fake/stream")
    w._open = cap_factory
    if process:
        w._process = process
    w.start()
    return w


def stop(*ws):
    for w in ws:
        w.stop_evt.set()
    for w in ws:
        w.join(timeout=5)
        assert not w.is_alive()


def test_slow_recognition_never_slows_reading_and_the_queue_stays_bounded(monkeypatch):
    monkeypatch.setattr(settings, "process_fps", 1000)  # offer a frame to recognition on every read
    seen = []

    def slow(frame):
        seen.append(1)
        time.sleep(0.3)
        return True
    w = start(9001, FakeCap, process=slow)
    time.sleep(1.5)
    m = dict(w.metrics)
    qsize = w.q.qsize()
    stop(w)
    assert m["frames_read"] > 100  # reading carried on at full speed
    assert m["frames_processed"] <= 6 and m["frames_dropped"] > 100  # recognition handled a few; the rest were replaced by newer ones
    assert qsize <= 1  # never more than one frame waiting: memory is bounded


def test_recognition_runs_at_most_the_configured_number_at_a_time_across_cameras(monkeypatch):
    monkeypatch.setattr(live, "_SLOTS", live.FairSlots(2))
    monkeypatch.setattr(settings, "process_fps", 1000)
    lock, state = threading.Lock(), {"now": 0, "max": 0}

    def work(frame):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return True
    ws = [start(9100 + i, FakeCap, process=work) for i in range(5)]
    time.sleep(1.0)
    stop(*ws)
    assert state["max"] == 2  # five cameras, two recognitions at once
    assert all(w.metrics["frames_processed"] > 0 for w in ws)  # every camera still got its turn


def test_a_dropped_connection_is_reopened_automatically_and_counted(monkeypatch):
    monkeypatch.setattr(health, "RETRY_EVERY_S", 0.05)
    monkeypatch.setattr(settings, "process_fps", 5)
    opened = []

    def factory():
        cap = FakeCap(fail_at=20 if not opened else None)
        opened.append(cap)
        return cap
    w = start(9200, factory, process=lambda f: True)
    time.sleep(1.0)
    m = dict(w.metrics)
    stop(w)
    assert len(opened) >= 2 and opened[0].released  # the broken handle was released before reopening
    assert m["reopens"] >= 1 and m["frames_read"] > 40  # and reading continued on the new connection


def test_the_worker_stops_cleanly_and_releases_the_camera():
    caps = []
    w = start(9300, lambda: caps.append(FakeCap()) or caps[-1], process=lambda f: True)
    time.sleep(0.2)
    stop(w)
    assert caps[0].released


def test_a_recognition_error_is_counted_and_does_not_stop_reading(monkeypatch):
    monkeypatch.setattr(settings, "process_fps", 50)

    def boom(frame):
        return False
    w = start(9400, FakeCap, process=boom)
    time.sleep(0.5)
    m = dict(w.metrics)
    stop(w)
    assert m["process_errors"] >= 1 and m["frames_read"] > 20


class FakeWorker:
    def __init__(self, cam_id, alive=True, stalled=False, kind="ip"):
        self.cam_id, self.kind, self._alive, self._stalled = cam_id, kind, alive, stalled
        self.stop_evt, self.states = threading.Event(), []
        self.q, self.metrics = __import__("queue").Queue(maxsize=1), {"frames_read": 0}

    def is_alive(self):
        return self._alive

    def stalled(self):
        return self._stalled

    def _set_state(self, online, reason=""):
        self.states.append((online, reason))


def test_the_supervisor_replaces_dead_and_stalled_workers_but_not_healthy_or_usb_ones(monkeypatch):
    m = live.Manager()
    synced = []
    monkeypatch.setattr(m, "sync", lambda: synced.append(1))
    dead, stuck, fine, usb = FakeWorker(1, alive=False), FakeWorker(2, stalled=True), FakeWorker(3), FakeWorker(4, stalled=True, kind="local_device")
    m.workers = {1: (("ip", "a"), dead), 2: (("ip", "b"), stuck), 3: (("ip", "c"), fine), 4: (("local_device", "0"), usb)}
    assert m.supervise() == 2 and synced == [1]
    assert set(m.workers) == {3, 4}  # healthy and USB workers untouched
    assert stuck.stop_evt.is_set() and stuck.states and stuck.states[0][0] is False and "stalled" in stuck.states[0][1]
    assert m.restarts == {1: 1, 2: 1}
    assert m.metrics(1)["worker"] == "none" and m.metrics(1)["restarts"] == 1
    assert m.supervise() == 0 and synced == [1]  # nothing more to do, no needless restart


def test_a_read_that_never_returns_is_reported_as_stalled(monkeypatch):
    monkeypatch.setattr(settings, "live_read_timeout_s", 0.3)
    release = threading.Event()

    class HangCap(FakeCap):
        def read(self):
            if self.n >= 3:
                release.wait(5)  # a dead RTSP stream: read() simply never returns
            return super().read()
    w = start(9500, HangCap, process=lambda f: True)
    time.sleep(0.2)
    assert not w.stalled()
    time.sleep(0.5)
    assert w.stalled()
    m = live.Manager()
    m.workers = {9500: (("ip", "x"), w)}
    assert m.metrics(9500)["worker"] == "stalled"
    release.set()
    stop(w)


def test_pipeline_metrics_are_part_of_the_camera_health_report(client):
    rows = client.get("/api/cameras/health").json()
    assert rows and all("pipeline" in r and r["pipeline"]["queue_max"] == 1 for r in rows)


def test_analysing_a_recording_creates_no_live_events_or_alerts_and_sends_nothing(client, lena, photos, tmp_path, monkeypatch):
    from app import notify
    sent = []
    for name in ("send_email", "send_sms", "dispatch", "notify_alert"):
        if hasattr(notify, name):
            monkeypatch.setattr(notify, name, lambda *a, **k: sent.append(name))
    with dbm.session_factory(system=True) as s:
        before = (s.scalar(select(func.count(Event.id))), s.scalar(select(func.count(Alert.id))))
    jid = make_job(client, lena, photos, tmp_path)
    assert run_direct(jid) == "done"
    with dbm.session_factory(system=True) as s:
        after = (s.scalar(select(func.count(Event.id))), s.scalar(select(func.count(Alert.id))))
    assert after == before and not sent
