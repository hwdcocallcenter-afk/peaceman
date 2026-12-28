"""Live pipeline measurements: incoming fps, read time, stalls, drift, preview build time, recognition delay, CPU, and how old the served picture is.
SIMULATED with fake cameras (frames at a known pace, recognition with a known duration), so the numbers can be checked against what was injected."""
import threading
import time

import numpy as np
import pytest

from app import health, live, livestats
from app.config import settings
from test_camera_setup import camera  # noqa: F401


@pytest.fixture(autouse=True)
def _throwaway_database(client):
    yield


# ---------------------------------------------------------------- the measuring tools
def test_window_summarises_median_p95_and_max_of_the_latest_values():
    w = livestats.Window(5)
    assert w.summary() is None
    for x in (10, 20, 30, 40, 50, 60, 70):  # only the last five are kept
        w.add(x)
    s = w.summary()
    assert s["n"] == 5 and s["median"] == 50 and s["max"] == 70 and s["p95"] == 70


def test_rate_meter_counts_events_per_second_over_its_horizon():
    r = livestats.RateMeter(10.0)
    for i in range(51):
        r.tick(100 + i * 0.1)  # 10 per second
    assert r.per_second() == pytest.approx(10.0, abs=0.1)
    r.tick(200.0)  # everything before is older than the horizon
    assert r.per_second() == 0.0


def test_gap_tracker_reports_the_longest_gap_and_how_many_stalls():
    g = livestats.GapTracker(60.0, 0.5)
    for t in (0, 0.04, 0.08, 0.9, 0.94):  # one 0.82 s stall
        g.frame(t)
    s = g.summary()
    assert s["stalls"] == 1 and s["longest_s"] == 0.82
    before = len(g.items)
    g.reset()  # a new connection does not count its first frame as late
    g.frame(1.0)
    assert len(g.items) == before and g.summary()["stalls"] == 1  # no gap was added by the reconnect


def test_lag_drift_is_zero_when_frames_keep_pace_and_grows_when_the_reader_falls_behind():
    on_time, late = livestats.LagDrift(), livestats.LagDrift()
    for i in range(100):
        on_time.update(1000 + i * 0.04, 1000 + i * 40)  # 25 fps in real time
        late.update(1000 + i * 0.08, 1000 + i * 40)  # frames consumed at half speed
    assert abs(on_time.summary()) < 0.01 and late.summary() == pytest.approx(3.96, abs=0.05)
    none = livestats.LagDrift()
    none.update(1.0, 0)  # a stream without usable timestamps reports nothing instead of a wrong number
    none.update(2.0, 0)
    assert none.summary() is None


def test_cpu_meters_see_busy_and_idle_threads():
    m = livestats.CpuMeter(2.0)
    end = time.time() + 0.6
    while time.time() < end:
        sum(i * i for i in range(2000))
        m.sample()
    assert 40 <= m.pct <= 110
    idle = livestats.CpuMeter(2.0)
    for _ in range(6):
        time.sleep(0.1)
        idle.sample()
    assert idle.pct < 20
    p = livestats.ProcessCpu()
    time.sleep(1.05)
    assert 0 <= p.sample() < 400


# ---------------------------------------------------------------- the worker records them
class PacedCap:
    """A fake camera: one 64x48 frame every `period` seconds; `pts_step` ms of stream time per frame; optional one-off stall."""

    def __init__(self, period=0.05, pts_step=50.0, stall_at=None, stall_s=0.0):
        self.period, self.pts_step, self.stall_at, self.stall_s, self.n = period, pts_step, stall_at, stall_s, 0

    def isOpened(self):
        return True

    def read(self):
        time.sleep(self.period)
        self.n += 1
        if self.stall_at and self.n == self.stall_at:
            time.sleep(self.stall_s)
        return True, np.zeros((48, 64, 3), np.uint8)

    def get(self, prop):
        return self.n * self.pts_step

    def release(self):
        pass

    def set(self, *a):
        return True


def run_worker(cap, process=None, seconds=2.5, cam_id=9801):
    w = live.Worker(cam_id, "ip", "http://fake/stream")
    w._open = lambda: cap
    if process:
        w._process = process
    w.start()
    time.sleep(seconds)
    perf = w.perf_summary()
    metrics = dict(w.metrics)
    w.stop_evt.set()
    w.join(timeout=5)
    return w, perf, metrics


def test_the_worker_measures_fps_read_time_preview_and_recognition_delay_against_what_was_injected(monkeypatch):
    monkeypatch.setattr(settings, "process_fps", 1000)  # offer a frame to recognition on every read
    monkeypatch.setattr(health, "RETRY_EVERY_S", 0.05)

    def slow(frame):
        time.sleep(0.12)  # recognition takes 120 ms
        return True
    w, p, m = run_worker(PacedCap(period=0.05), process=slow, seconds=3.0)
    assert 12 <= p["incoming_fps"] <= 21 and p["resolution"] == "64x48" and p["last_frame_age_ms"] is not None and p["last_frame_age_ms"] < 500
    assert p["read_ms"]["n"] > 20 and 35 <= p["read_ms"]["median"] <= 90  # about the 50 ms the fake camera takes per frame
    assert p["frame_gaps"]["stalls"] == 0 and p["frame_gaps"]["longest_s"] < 0.5
    assert p["preview"]["build_ms"]["n"] >= 5 and p["preview"]["jpeg_kb"]["median"] > 0 and 3 <= p["preview"]["pictures_per_s"] <= 6  # about 5 a second
    r = p["recognition"]
    assert 100 <= r["analysis_ms"]["median"] <= 220  # the injected 120 ms
    assert r["frame_to_result_ms"]["median"] >= r["analysis_ms"]["median"] and r["queue_wait_ms"]["median"] < 150
    assert r["submitted"] > r["processed"] > 5 and r["replaced_by_newer"] > 0  # the newest frame wins; nothing queues up
    assert set(p["thread_cpu_pct"]) == {"reader", "recognition"} and all(isinstance(v, (int, float)) for v in p["thread_cpu_pct"].values())
    assert w.latest_seq >= 5 and p["preview"]["newest_age_ms"] is not None


def test_a_stall_in_the_picture_is_counted(monkeypatch):
    monkeypatch.setattr(settings, "process_fps", 1)
    _w, p, _m = run_worker(PacedCap(period=0.04, stall_at=15, stall_s=0.8), process=lambda f: True, seconds=2.6, cam_id=9802)
    assert p["frame_gaps"]["stalls"] == 1 and p["frame_gaps"]["longest_s"] >= 0.75


def test_a_reader_that_falls_behind_the_stream_shows_a_rising_drift(monkeypatch):
    monkeypatch.setattr(settings, "process_fps", 1)
    _w, ok, _ = run_worker(PacedCap(period=0.04, pts_step=40.0), process=lambda f: True, seconds=2.6, cam_id=9803)  # frames consumed as fast as they are stamped
    _w2, behind, _ = run_worker(PacedCap(period=0.08, pts_step=40.0), process=lambda f: True, seconds=3.0, cam_id=9804)  # half speed
    assert ok["stream_lag_drift_s"] is not None and abs(ok["stream_lag_drift_s"]) < 0.35
    assert behind["stream_lag_drift_s"] is not None and behind["stream_lag_drift_s"] > 0.8


# ---------------------------------------------------------------- what the API shows
def test_the_camera_health_report_carries_the_measurements_and_the_server_cpu(client):
    cam = camera(client, "CAM-02")
    w = live.Worker(cam["id"], "ip", "http://fake/stream")
    w.perf["fps"].tick(time.time())
    w.perf["read_ms"].add(31.0)
    live.manager.workers[cam["id"]] = (("ip", "http://fake/stream"), w)
    try:
        rows = {r["code"]: r for r in client.get("/api/cameras/health").json()}
        p = rows["CAM-02"]["pipeline"]
        assert p["perf"]["read_ms"]["median"] == 31.0 and "recognition" in p["perf"] and "frame_gaps" in p["perf"] and "server_cpu_pct" in p
        assert "perf" not in rows["CAM-01"]["pipeline"]  # a camera without a worker has no measurements
    finally:
        live.manager.workers.pop(cam["id"], None)


def test_the_picture_endpoint_says_how_old_the_picture_is_and_which_one_it_is(client, monkeypatch):
    cam = camera(client, "CAM-02")
    assert client.put(f"/api/cameras/{cam['id']}", json={"source_type": "ip", "source_url": "rtsp://127.0.0.1:9/x"}).status_code == 200
    monkeypatch.setattr(live.manager, "latest_meta", lambda cid: (b"\xff\xd8jpegdata", 42, 137))
    r = client.get(f"/api/cameras/{cam['id']}/frame")
    assert r.status_code == 200 and r.headers["x-frame-age-ms"] == "137" and r.headers["x-frame-seq"] == "42" and r.content[:2] == b"\xff\xd8"
    monkeypatch.setattr(live.manager, "latest_meta", lambda cid: None)
    assert client.get(f"/api/cameras/{cam['id']}/frame").status_code == 404  # still never a stale or generated picture
    sim = camera(client, "CAM-01")
    assert "x-frame-age-ms" not in client.get(f"/api/cameras/{sim['id']}/frame").headers  # generated demo footage has no capture age


def test_latest_meta_reports_a_fresh_picture_and_nothing_for_a_stale_one(monkeypatch):
    m = live.Manager()
    w = live.Worker(1, "ip", "rtsp://x/y")
    w.latest, w.latest_at, w.latest_seq = b"jpeg", time.time() - 0.25, 7
    m.workers[1] = (("ip", "x"), w)
    data, seq, age = m.latest_meta(1)
    assert data == b"jpeg" and seq == 7 and 200 <= age <= 600
    monkeypatch.setattr(settings, "health_stale_seconds", 0.1)
    assert m.latest_meta(1) is None and m.latest_meta(2) is None
