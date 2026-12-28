"""Long-running verification. NOT part of the normal suite: each test runs only when asked for with an environment variable.

  SCALE_HOURS=168   a generated recording of that many HOURS (1 frame per second, so 168 h = 604,800 frames), analysed by a REAL
                    worker process that is killed part-way and resumed by a second one. Ground truth is known, so the findings,
                    their video timestamps and their thumbnails are checked against what was scheduled in the video.
  SOAK_MINUTES=30   five network cameras (real TCP connections to local MJPEG servers) plus a long-video analysis running at the
                    same time, with outages and a server restart; frame freshness, memory and threads are sampled all the way.

What they prove, and what they cannot:  a generated recording is mostly empty and encoded with the mp4v codec, so it proves the
duration/timestamp/checkpoint/resume machinery at 168 h scale, NOT the speed or accuracy on 168 h of real crowded H.264 footage.
The soak uses simulated cameras on localhost for minutes, NOT physical cameras for 24 hours.
"""
import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes

import cv2
import numpy as np
import pytest
from sqlalchemy import func, select, update

from app import db as dbm
from app import health, live, videojobs, videostore
from app.config import settings
from app.db import Alert, Event, VideoFinding, VideoJob
from test_video_investigation import branch_id, confirm_two, enroll, photos, upload  # noqa: F401
from test_motion_recognition import head, paste

REPORT = os.getenv("SCALE_REPORT") or os.path.join(os.path.dirname(__file__), "..", "scale_report.json")


def _children(pid):
    """Direct child process ids (Windows). On Windows the venv python.exe is a launcher whose child is the real interpreter."""
    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    out = []
    try:
        e = PE()
        e.dwSize = ctypes.sizeof(e)
        ok = k32.Process32First(snap, ctypes.byref(e))
        while ok:
            if e.th32ParentProcessID == pid:
                out.append(e.th32ProcessID)
            ok = k32.Process32Next(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out


def rss_mb(pid=None):
    """Working-set size in MB of a process and its direct children (Windows)."""
    if sys.platform != "win32":
        return 0.0
    pid = pid or os.getpid()
    return round(sum(_rss_one(p) for p in [pid] + _children(pid)), 1)


def _rss_one(pid):

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
    k32, ps = ctypes.windll.kernel32, ctypes.windll.psapi
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED_INFORMATION | VM_READ
    if not h:
        return 0.0
    try:
        c = PMC()
        c.cb = ctypes.sizeof(c)
        ps.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb)
        return round(c.WorkingSetSize / 1048576, 1)
    finally:
        k32.CloseHandle(h)


def add_report(key, value):
    try:
        data = json.load(open(REPORT)) if os.path.exists(REPORT) else {}
    except Exception:  # noqa: BLE001
        data = {}
    data[key] = value
    json.dump(data, open(REPORT, "w"), indent=1, default=str)


# =============================================================================== 168-hour recording
SCALE_HOURS = float(os.getenv("SCALE_HOURS", "0"))


def write_recording(path, hours, schedule, bg, frames):
    """1 frame per second for `hours`. schedule: [(t_from_s, t_to_s, key)] in order; frames[key] is the picture shown meanwhile."""
    total = int(hours * 3600)
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 1, (bg.shape[1], bg.shape[0]))
    assert w.isOpened()
    t = 0
    for a, b, key in schedule:
        a, b = min(a, total), min(b, total)
        for _ in range(a - t):
            w.write(bg)
        for _ in range(b - a):
            w.write(frames[key])
        t = max(t, b)
    for _ in range(total - t):
        w.write(bg)
    w.release()
    return total


@pytest.mark.skipif(not SCALE_HOURS, reason="set SCALE_HOURS (e.g. 168) to run the long-recording verification")
def test_a_long_recording_is_analysed_by_a_real_worker_killed_midway_resumed_and_checked_against_what_was_scheduled(client, lena, photos, tmp_path, monkeypatch):
    H = SCALE_HOURS
    total = int(H * 3600)
    f = H / 168.0  # the schedule scales with the length, so a shorter dry run has the same shape
    S = lambda s: int(s * f)  # noqa: E731
    schedule = [  # (from, to, who)  seconds into the recording
        (S(600), S(600) + 600, "lena"),                  # 10 minutes, 10 minutes in
        (S(108000), S(108000) + 300, "messi"),           # a person who is NOT registered, at 30 h
        (S(302400), S(302400) + 6 * 3600 if f >= 1 else S(302400) + int(1200 * f * 6), "lena"),  # a long stay (6 h), starting at 84 h
        (S(360000), S(360000) + 20, "lena"),             # a 20-second glance at 100 h: shorter than the sampling interval x 4
        (total - 600, total - 10, "lena"),            # the last minutes before the recording ends
    ]
    l_img, l_px = head(photos["lena"][0])
    m_img, m_px = head(photos["messi"][0])
    bg = np.full((180, 320, 3), 95, np.uint8)
    frames = {}
    for key, (img, px) in {"lena": (l_img, l_px), "messi": (m_img, m_px)}.items():
        fr = bg.copy()
        paste(fr, img, px, 160, 90, 110)
        frames[key] = fr
    path = tmp_path / "long.mp4"
    t0 = time.time()
    assert write_recording(path, H, schedule, bg, frames) == total
    gen_s = time.time() - t0
    size_mb = path.stat().st_size / 1048576
    print(f"\n[scale] generated {H:g} h ({total:,} frames) in {gen_s:.0f}s, file {size_mb:.1f} MB")

    enroll(client, "DEMO-1001", lena)
    with dbm.session_factory(system=True) as s:  # the seeded sample history already has events and alerts; the analysis must add none
        rows_before = (s.scalar(select(func.count(Event.id))), s.scalar(select(func.count(Alert.id))))
    monkeypatch.setattr(settings, "min_face_px", 20)
    monkeypatch.setattr(settings, "min_sharpness", 0)
    monkeypatch.setattr(settings, "video_duty", 1.0)
    monkeypatch.setattr(settings, "video_checkpoint_s", 2.0)
    monkeypatch.setattr(settings, "video_max_seconds", 168 * 3600)
    start_utc = "2026-10-19T00:00:00Z"  # an invented but explicit start, to check clock times
    t0 = time.time()
    r = upload(client, path.read_bytes(), interval_s=5.0, recorded_start=start_utc)
    assert r.status_code == 201, r.text
    job = r.json()
    jid = job["id"]
    print(f"[scale] upload + probe {time.time() - t0:.1f}s: duration {job['duration_s']:,.0f}s ({job['duration_s'] / 3600:.2f} h), scope={job['scope']}, codec={job['codec']}, estimate={job['estimate']}")
    assert abs(job["duration_s"] - total) < 2 and job["scope"] == ("registered" if H > 2 else "all")

    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="running"))
        s.commit()
    kill_at = S(302400) + int(0.5 * (S(302400) + 6 * 3600 - S(302400))) if f >= 1 else S(302400) + int(0.4 * 1200 * f * 6)
    first = videojobs.launch_process(jid, 1)
    peak = {"first": 0.0, "second": 0.0}
    stop_mem = threading.Event()

    def watch(handle, key):
        while not stop_mem.is_set() and handle.poll() is None:
            peak[key] = max(peak[key], rss_mb(handle.proc.pid))
            time.sleep(1.0)
    th = threading.Thread(target=watch, args=(first, "first"), daemon=True)
    th.start()
    t_run = time.time()
    saved = 0
    while time.time() - t_run < 3600 * 2:
        with dbm.session_factory(system=True) as s:
            row = s.get(VideoJob, jid)
            saved = row.resume_frame
        if saved >= kill_at:
            break
        assert first.poll() is None, f"the first worker ended before the kill point (saved position {saved:,})"
        time.sleep(0.2)
    assert saved >= kill_at, "kill point never reached"
    first.proc.kill()  # nothing can clean up
    first.proc.wait(timeout=30)
    first_s = time.time() - t_run
    with dbm.session_factory(system=True) as s:
        mid = s.get(VideoJob, jid)
        mid_findings = s.scalar(select(func.count(VideoFinding.id)).where(VideoFinding.job_id == jid))
        assert mid.status == "running" and mid.resume_frame >= kill_at
    print(f"[scale] first worker killed after {first_s:.0f}s at saved position frame {saved:,} ({saved / total:.0%}); findings already stored: {mid_findings}; peak RSS {peak['first']} MB")
    assert mid_findings >= 1, "the 10-minute appearance had already been stored while the analysis was still running"

    assert videojobs.manager.recover() == 1
    with dbm.session_factory(system=True) as s:
        row = s.get(VideoJob, jid)
        assert row.status == "queued" and row.resumed == 1
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="running"))
        s.commit()
    second = videojobs.launch_process(jid, 1)
    th2 = threading.Thread(target=watch, args=(second, "second"), daemon=True)
    th2.start()
    t_run2 = time.time()
    while second.poll() is None and time.time() - t_run2 < 3600 * 3:
        time.sleep(1.0)
    stop_mem.set()
    assert second.poll() == 0, f"the second worker did not finish cleanly (exit {second.poll()})"
    second_s = time.time() - t_run2
    done = client.get(f"/api/investigations/{jid}").json()
    print(f"[scale] second worker finished in {second_s:.0f}s; status={done['status']} progress={done['progress']} frames_done={done['frames_done']:,} peak RSS {peak['second']} MB")
    assert done["status"] == "done" and done["progress"] == 1.0 and done["can_resume"] is False

    res = client.get(f"/api/investigations/{jid}/findings").json()
    items = res["findings"] if isinstance(res, dict) else res
    conf = sorted([x for x in items if x["lane"] == "confirmed"], key=lambda x: x["start_s"])
    print("[scale] findings:", [(x["lane"], x["start_s"], x["end_s"], x["video_time"], (x.get("clock_time") or {}).get("from")) for x in conf])
    want = [(S(600), S(600) + 600), (S(302400), S(302400) + 6 * 3600 if f >= 1 else S(302400) + int(1200 * f * 6)), (total - 600, total - 10)]
    glance = (S(360000), S(360000) + 20)
    main = [x for x in conf if (x["end_s"] - x["start_s"]) > 120]
    assert len(main) == len(want), f"expected {len(want)} long appearances, got {[(x['start_s'], x['end_s']) for x in conf]}"
    for x, (a, b) in zip(main, want):
        assert a - 1 <= x["start_s"] <= a + 12 and b - 12 <= x["end_s"] <= b + 1, ((x["start_s"], x["end_s"]), (a, b))  # within two sampling intervals
    spans = [(x["start_s"], x["end_s"]) for x in conf]
    assert all(spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1)), "findings overlap: duplicated or split results"
    assert len({(round(a), round(b)) for a, b in spans}) == len(spans), "duplicate finding"
    brief = [x for x in conf if (glance[0] - 10) <= x["start_s"] <= glance[1] + 10]
    print(f"[scale] the 20-second glance at 100 h: {'found' if brief else 'not reported (shorter than the usual 4x interval; documented trade-off)'}")
    assert all(x["student"] and x["student"]["student_code"] == "DEMO-1001" for x in conf)

    # timestamps: video time and (declared) clock time
    for x, (a, _b) in zip(main, want):
        ck = x["clock_time"]["from"]
        assert ck.startswith(("2026-10-19", "2026-10-2")), ck
    first_clock = main[1]["clock_time"]["from"]  # 84 h after Monday 19 Oct 00:00 UTC = Thursday 22 Oct 12:00 UTC (displayed in the viewer's zone)
    print(f"[scale] 84 h in = clock {first_clock} (recording start declared as {start_utc})")

    # thumbnails: real, encrypted at rest, served as images
    for x in conf:
        assert x["thumb_url"], "a confirmed finding has no thumbnail"
        r = client.get(x["thumb_url"])
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/") and len(r.content) > 500
        img = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
        assert img is not None and min(img.shape[:2]) >= 40  # a decodable crop of a face
    stored = [p for p in (videostore.root().rglob("*.thumb"))]
    assert stored and all(not p.read_bytes().startswith(b"\xff\xd8") for p in stored), "thumbnails must be encrypted on disk"

    # integrity and safety
    with dbm.session_factory(system=True) as s:
        row = s.get(VideoJob, jid)
        assert row.unknown_seen + row.uncertain_seen >= 1 and row.scope == "registered"  # the unregistered person was counted, not listed
        assert s.scalar(select(func.count(VideoFinding.id)).where(VideoFinding.job_id == jid, VideoFinding.kind != "confirmed")) == 0
        assert (s.scalar(select(func.count(Event.id))), s.scalar(select(func.count(Alert.id)))) == rows_before, "recorded-video analysis created live events or alerts"
    assert not videostore.ckpt_path(1, jid).exists()
    add_report("scale", {"hours": H, "frames": total, "generate_s": round(gen_s), "file_mb": round(size_mb, 1), "first_worker_s": round(first_s), "second_worker_s": round(second_s),
                         "killed_at_frame": saved, "peak_rss_mb_first": peak["first"], "peak_rss_mb_second": peak["second"],
                         "findings": [(x["start_s"], x["end_s"]) for x in conf], "glance_found": bool(brief), "codec": job["codec"]})

    # cancellation of a long job (real worker, through the manager)
    r = upload(client, path.read_bytes(), interval_s=5.0)
    jid2 = r.json()["id"]
    monkeypatch.setattr(videojobs.manager, "launcher", videojobs.launch_process)
    end = time.time() + 600
    while time.time() < end:
        videojobs.manager.tick()
        row = job_state(jid2)
        if row.status == "running" and row.resume_frame > 0:
            break
        time.sleep(0.5)
    assert job_state(jid2).resume_frame > 0, "the second job never saved a position"
    pid = videojobs.manager.handle.proc.pid if getattr(videojobs.manager, "handle", None) else None
    assert client.post(f"/api/investigations/{jid2}/cancel").status_code == 200
    end = time.time() + 120
    while time.time() < end and job_state(jid2).status != "cancelled":
        videojobs.manager.tick()
        time.sleep(0.5)
    row = job_state(jid2)
    assert row.status == "cancelled" and row.resume_frame == 0
    assert not videostore.ckpt_path(1, jid2).exists()
    with dbm.session_factory(system=True) as s:
        assert s.scalar(select(func.count(VideoFinding.id)).where(VideoFinding.job_id == jid2)) == 0
    end = time.time() + 60
    while pid and time.time() < end and rss_mb(pid) > 0.0:  # the worker finishes its cancellation and exits
        videojobs.manager.tick()
        time.sleep(0.5)
    assert not pid or rss_mb(pid) == 0.0, "the cancelled worker process is still running"
    print("[scale] cancellation of a running long job: worker stopped, findings, thumbnails and checkpoint removed")

    # deletion
    assert client.delete(f"/api/investigations/{jid}").status_code in (200, 204)
    with dbm.session_factory(system=True) as s:
        assert s.get(VideoJob, jid) is None and s.scalar(select(func.count(VideoFinding.id)).where(VideoFinding.job_id == jid)) == 0
    print("[scale] deletion removed the job and its findings")


def job_state(jid):
    with dbm.session_factory(system=True) as s:
        return s.get(VideoJob, jid)


# =============================================================================== soak
SOAK_MINUTES = float(os.getenv("SOAK_MINUTES", "0"))


@pytest.mark.skipif(not SOAK_MINUTES, reason="set SOAK_MINUTES (e.g. 30) to run the five-camera soak")
def test_five_network_cameras_soak_with_outages_a_server_restart_and_a_long_video_running_at_the_same_time(client, lena, photos, tmp_path, monkeypatch):
    from test_camera_setup import Cam, src, state
    from test_video_investigation import make_video
    monkeypatch.setattr(settings, "live_workers_enabled", True)
    monkeypatch.setattr(settings, "process_fps", 2)
    monkeypatch.setattr(settings, "health_stale_seconds", 5)
    monkeypatch.setattr(settings, "live_read_timeout_s", 5)
    monkeypatch.setattr(health, "RETRY_EVERY_S", 1.0)
    monkeypatch.setattr(settings, "min_face_px", 20)
    monkeypatch.setattr(settings, "min_sharpness", 0)
    monkeypatch.setattr(settings, "video_duty", 0.5)
    codes = ["CAM-01", "CAM-02", "CAM-03", "CAM-04", "CAM-05"]
    colours = [(200, 30, 30), (30, 200, 30), (30, 30, 200), (200, 200, 30), (30, 200, 200)]
    servers = {c: Cam(col) for c, col in zip(codes, colours)}
    ports = {c: s.port for c, s in servers.items()}
    ids = {}
    from test_live import camera
    try:
        for c in codes:
            ids[c] = camera(client, c)["id"]
            assert client.put(f"/api/cameras/{ids[c]}", json={"source": src(port=ports[c], path="/")}).status_code == 200

        # a long video analysed by a real worker for the whole soak (re-queued whenever it finishes)
        enroll(client, "DEMO-1001", lena)
        l_img, l_px = head(photos["lena"][0])
        vid = make_video(tmp_path, [(l_img, l_px, 320, 180, 110, 10.0, 60.0)], seconds=240, size=(640, 360))

        def queue_video():
            r = upload(client, vid, interval_s=0.5)
            assert r.status_code == 201, r.text
            return r.json()["id"]

        monkeypatch.setattr(videojobs.manager, "launcher", videojobs.launch_process)
        videojobs.manager.start() if hasattr(videojobs.manager, "start") else None

        with dbm.session_factory(system=True) as s:
            soak_alerts0 = s.scalar(select(func.count(Alert.id)))
        t_end = time.time() + SOAK_MINUTES * 60
        base_threads = threading.active_count()
        base_rss = rss_mb()
        samples, events = [], []
        planned_down = {}  # camera -> until when it is down on purpose
        jobs_done = 0
        vid_id = queue_video()
        next_outage, outage_i, restarted = time.time() + 45, 0, False
        t0 = time.time()
        while time.time() < t_end:
            now = time.time()
            videojobs.manager.tick()
            if job_state(vid_id).status in ("done", "failed", "cancelled"):
                jobs_done += 1 if job_state(vid_id).status == "done" else 0
                vid_id = queue_video()
            if now >= next_outage:  # one camera at a time loses its network for 25 s, then comes back on the same address
                c = codes[outage_i % 5]
                outage_i += 1
                servers[c].stop()
                planned_down[c] = now + 25
                events.append((round(now - t0), "down", c))
                next_outage = now + 60
            for c in list(planned_down):
                if now >= planned_down[c]:
                    servers[c] = Cam(colours[codes.index(c)], port=ports[c])
                    events.append((round(now - t0), "up", c))
                    planned_down.pop(c)
            if not restarted and now - t0 >= SOAK_MINUTES * 30:  # half way: the server process restarts its camera workers
                restarted = True
                live.manager.stop_all()
                live.manager.sync()
                events.append((round(now - t0), "server-restart", "all"))
            row = {"t": round(now - t0), "states": {c: state(client, c) for c in codes}, "rss": rss_mb(), "threads": threading.active_count(),
                   "frames": {c: live.manager.metrics(ids[c]).get("frames_read", 0) for c in codes}, "down": sorted(planned_down)}
            samples.append(row)
            time.sleep(5)

        # everything must be LIVE again once planned outages are over
        for c in list(planned_down):
            servers[c] = Cam(colours[codes.index(c)], port=ports[c])
        deadline = time.time() + 60
        while time.time() < deadline and not all(state(client, c) == "LIVE" for c in codes):
            time.sleep(2)
        final = {c: state(client, c) for c in codes}
        # availability of cameras that were NOT deliberately down (skip the 25 s after each restart/outage for reconnect time)
        bad = 0
        total = 0
        for r in samples:
            for c in codes:
                if c in r["down"]:
                    continue
                total += 1
                recent = [e for e in events if e[2] in (c, "all") and 0 <= r["t"] - e[0] <= 20]
                if r["states"][c] != "LIVE" and not recent:
                    bad += 1
        pipeline = {c: live.manager.metrics(ids[c]) for c in codes}
        rss_growth = max(r["rss"] for r in samples) - base_rss
        thread_growth = max(r["threads"] for r in samples) - base_threads
        with dbm.session_factory(system=True) as s:
            alerts = s.scalar(select(func.count(Alert.id))) - soak_alerts0
            vevents = s.scalar(select(func.count(Event.id)).where(Event.input_source == "live", Event.outcome != "technical"))
        report = {"minutes": SOAK_MINUTES, "samples": len(samples), "events": events, "final": final, "availability_samples_bad": bad, "availability_samples_total": total,
                  "rss_base_mb": base_rss, "rss_max_growth_mb": round(rss_growth, 1), "thread_growth": thread_growth, "long_videos_completed": jobs_done,
                  "pipeline": {c: {k: v for k, v in m.items() if k in ("frames_read", "frames_processed", "frames_dropped", "reopens", "restarts", "process_errors")} for c, m in pipeline.items()}}
        print("\n[soak]", json.dumps(report, indent=1, default=str))
        add_report("soak", report)
        assert all(v == "LIVE" for v in final.values()), final
        assert bad / max(total, 1) < 0.03, f"{bad}/{total} samples of an undisturbed camera were not LIVE"
        assert rss_growth < 300 and thread_growth <= 12, (rss_growth, thread_growth)
        assert alerts == 0 and vevents == 0, "colour-only frames must produce no alerts or live sightings"
        assert jobs_done >= 1 or job_state(vid_id).progress > 0, "the long-video analysis made no progress while the cameras ran"
    finally:
        for s in servers.values():
            if s.alive:
                s.stop()
        live.manager.stop_all()
        videojobs.manager.stop() if hasattr(videojobs.manager, "stop") else None
