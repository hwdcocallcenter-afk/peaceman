"""Server-side live monitoring workers: IP cameras (RTSP/HTTP), local USB webcams attached to this computer, and
prerecorded demo video files.

Each worker reads its source continuously, keeps the newest frame for the MJPEG tile, and runs face detection + identity
matching on frames at PROCESS_FPS without any operator action. Workers are independent threads: a failure, a missing
device or a slow source on one camera never stops another. Browser webcams (CAM-05 by default) are processed by the
frontend posting frames to /api/recognize (the browser owns that device).
"""
import logging
import queue
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

import cv2
from sqlalchemy import select

from . import backoff, crypto, health, hub, livestats, service
from .config import settings
from .db import Camera, session_factory

log = logging.getLogger("live")
LABELS = {"video_file": "VIDEO DEMO - PRERECORDED FILE", "ip": "LIVE - IP CAMERA", "local_device": "LIVE - LOCAL USB CAMERA"}
LIVE_STATUS = {"video_file": "demo", "ip": "online", "local_device": "online"}
SERVER_KINDS = tuple(LABELS)
MAX_DEVICE_INDEX = 9
CONFIG_STAGES = ("auth", "path", "codec")  # a wrong login, path or format does not fix itself: retrying only hammers the camera (a recorder locks the account)


def resolve_media(name: str) -> Optional[Path]:
    """Video demo files must live inside DEMO_MEDIA_DIR (no arbitrary file reads)."""
    base = settings.demo_media_dir.resolve()
    p = (base / name).resolve()
    return p if base in p.parents and p.is_file() else None


def open_device(index: int):
    """Open a local camera by index. On Windows DirectShow gives the most reliable enumeration."""
    return cv2.VideoCapture(index, cv2.CAP_DSHOW) if sys.platform == "win32" else cv2.VideoCapture(index)


def hw_params(mode: str = "") -> list:
    """Capture parameters that ask the graphics chip to decode (LIVE_HW_DECODE = any | d3d11). Empty when hardware decoding is off or unavailable in this OpenCV."""
    mode = (mode or settings.live_hw_decode).lower()
    if mode == "off" or not hasattr(cv2, "CAP_PROP_HW_ACCELERATION"):
        return []
    kind = getattr(cv2, "VIDEO_ACCELERATION_D3D11", None) if mode == "d3d11" else getattr(cv2, "VIDEO_ACCELERATION_ANY", None)
    return [] if kind is None else [cv2.CAP_PROP_HW_ACCELERATION, kind]


def open_stream(source: str, hw: bool = True):
    """Open a network source with exactly ONE connection attempt. RTSP/HTTP streams get the library's own open and read time limits, so a dead camera returns an
    error instead of blocking its thread for the operating system's default (often over a minute). With LIVE_HW_DECODE (and hw=True) the graphics chip decodes;
    this function never retries by itself: if the hardware path fails, the caller (the camera worker) decides to use software at its NEXT, normally spaced attempt,
    so a recorder never sees two sessions from one attempt."""
    if source.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
        ms = int(settings.live_read_timeout_s * 1000)
        try:
            return cv2.VideoCapture(source, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, ms, cv2.CAP_PROP_READ_TIMEOUT_MSEC, ms] + (hw_params() if hw else []))
        except (TypeError, cv2.error):
            pass
    return cv2.VideoCapture(source)


_SUBTYPE = re.compile(r"([?&]subtype=)0(?=&|$)")


def stream_url(source: str, code: str = "", cfg=settings) -> str:
    """The address a camera is OPENED with. A recorder channel address with subtype=0 (main stream) is opened as its sub stream (subtype=1) unless
    sub streams are switched off or this camera is listed in LIVE_MAIN_STREAM_CAMERAS. Any other address is returned unchanged. The saved address is never altered."""
    if not cfg.live_substream or not source.lower().startswith(("rtsp://", "rtsps://")) or "/cam/realmonitor" not in source:
        return source
    keep = {c.strip().upper() for c in cfg.live_main_stream_cameras.split(",") if c.strip()}
    if code and code.upper() in keep:
        return source
    return _SUBTYPE.sub(rf"\g<1>{cfg.live_substream_index}", source)


def valid_device_index(text: str) -> Optional[int]:
    return int(text) if text.isdigit() and int(text) <= MAX_DEVICE_INDEX else None


class FairSlots:
    """A counting lock that serves waiters strictly in arrival order, so with more cameras than slots none is starved."""

    def __init__(self, n: int):
        self.n, self.busy, self.turn, self.next = max(1, n), 0, 0, 0
        self.cv = threading.Condition()

    def __enter__(self):
        with self.cv:
            mine, self.next = self.next, self.next + 1
            while mine != self.turn or self.busy >= self.n:
                self.cv.wait()
            self.turn += 1
            self.busy += 1
            self.cv.notify_all()

    def __exit__(self, *exc):
        with self.cv:
            self.busy -= 1
            self.cv.notify_all()


_SLOTS = FairSlots(settings.live_max_concurrent)  # recognition is the heavy step: only this many frames at once, however many cameras


class Worker(threading.Thread):
    """Two threads per camera. This one only reads and publishes frames, so a slow recognition can never stop the picture or the reconnect logic.
    A second thread recognises frames from a queue of ONE: while it is busy the newest frame replaces the waiting one (counted as dropped), so
    memory is bounded and recognition always sees the most recent frame instead of falling further behind."""

    def __init__(self, cam_id: int, kind: str, source: str):
        super().__init__(daemon=True, name=f"cam-{cam_id}")
        self.cam_id, self.kind, self.source = cam_id, kind, source
        self.code = ""  # set by the Manager: which cameras keep the main stream is decided by code
        self.hw_off = False  # hardware decoding failed to open this camera once: software is used from the next attempt on
        self.use_main = False  # the sub stream was not there for this camera: its saved (main stream) address is used
        self._last_lag_reopen = 0.0
        self.stop_evt = threading.Event()
        self.q: queue.Queue = queue.Queue(maxsize=1)
        self.read_started: Optional[float] = None  # set while a read is in progress: a read that never returns is how a dead RTSP stream hangs a thread
        self.metrics = {"frames_read": 0, "frames_processed": 0, "frames_dropped": 0, "process_errors": 0, "reopens": 0, "last_process_ms": None,
                        "started_at": time.time(), "last_read_at": None, "lag_reopens": 0}
        self.perf = {  # measurements for the camera health page (numbers only): see livestats.py
            "read_ms": livestats.Window(300), "read_cpu_ms": livestats.Window(300), "build_ms": livestats.Window(100), "jpeg_kb": livestats.Window(100),
            "rec_wait_ms": livestats.Window(100), "rec_ms": livestats.Window(100), "rec_total_ms": livestats.Window(100),
            "fps": livestats.RateMeter(10.0), "builds": livestats.RateMeter(10.0), "gaps": livestats.GapTracker(60.0, 0.5), "drift": livestats.LagDrift(),
            "reader_cpu": livestats.CpuMeter(), "rec_cpu": livestats.CpuMeter(), "resolution": None, "submitted": 0}
        self.latest_seq = 0
        self.latest: Optional[bytes] = None
        self.latest_at = 0.0  # when `latest` was taken: a picture older than the freshness limit is never shown as the live view
        self.connected: Optional[bool] = None
        self.on_exit = None  # set by the Manager: releases device claims when the thread really ends
        self._diag_codecs: list = []
        self.predecessor: Optional[threading.Thread] = None  # the worker this one replaces: it waits for it to end, so a camera never has two connections of ours
        self._backoff = backoff.Backoff()
        self._last_stage, self._same_stage, self._ok_since = None, 0, None
        self.retry = {"attempts": 0, "stage": None, "message": "", "next_retry_in_s": None, "parked": False}  # shown on the camera health page
        self.retry_history: deque = deque(maxlen=50)  # the delays used between attempts (diagnostics)

    # -- helpers
    def _open(self):
        if self.kind == "video_file":
            p = resolve_media(self.source)
            return cv2.VideoCapture(str(p)) if p else None
        if self.kind == "local_device":
            idx = valid_device_index(self.source)
            return open_device(idx) if idx is not None else None
        return open_stream(self._url(), hw=not self.hw_off)

    def _url(self) -> str:
        return self.source if self.use_main else stream_url(self.source, self.code)

    def stalled(self) -> bool:
        started = self.read_started
        return started is not None and time.time() - started > settings.live_read_timeout_s

    def _connect(self):
        """Open the source -> (capture, stage, reason). An RTSP camera is first asked with ONE plain RTSP request: a refused login, a wrong path or a port that
        does not speak RTSP is reported as exactly that, and the decoder (which would repeat the login several times by itself, on several transports) is not started."""
        self._diag_codecs = []
        if self.kind == "ip" and self.source.lower().startswith("rtsp://"):
            try:
                from . import camerasetup
                d = camerasetup.diagnose("ip", self._url())
                if d and not d["ok"] and d["stage"] == "path" and self._url() != self.source:  # no sub stream on this channel: use the main stream, as before
                    log.warning("camera %s: no sub stream at its address; using the main stream", self.cam_id)
                    self.use_main = True
                    d = camerasetup.diagnose("ip", self._url())
            except Exception:  # noqa: BLE001
                d = None
            if d and not d["ok"]:
                return None, d["stage"], d["message"][:300]
            if d:
                self._diag_codecs = d.get("codecs") or []
        if self.stop_evt.is_set():
            return None, "stopped", "stopping"
        cap = self._open()
        if cap is None or not cap.isOpened():
            if cap is not None:
                cap.release()
            if hw_params() and not self.hw_off and self._diag_codecs:  # the recorder answered RTSP correctly and named the video, yet the decoder could not open it: suspect the hardware path
                self.hw_off = True  # not retried now (one session per attempt): the next attempt, after the normal back-off, opens in software
                log.warning("camera %s: the stream did not open with hardware decoding; the next attempt uses software", self.cam_id)
            if self._diag_codecs:
                return None, "decoder", f"RTSP answered correctly (video: {', '.join(self._diag_codecs)}) but the decoder could not open the stream."
            return None, "open", self._open_failure_reason()
        return cap, None, ""

    def _fail(self, h, stage: str, reason: str, lost: bool = False) -> bool:
        """Record a failed attempt and wait before the next one: the delay doubles (with jitter) up to LIVE_RETRY_MAX_S. A camera that REFUSES the login or has no
        stream at that path is retried only a few times (LIVE_CONFIG_FAIL_LIMIT) and then left alone until its connection is edited: more attempts cannot succeed
        and would get the account locked. Returns False when the worker has been stopped."""
        (h.on_lost if lost else h.on_attempt_failed)(reason)
        self._set_state(False, reason)
        self._same_stage = self._same_stage + 1 if stage == self._last_stage else 1
        self._last_stage = stage
        cfg = stage in CONFIG_STAGES
        if cfg and self._same_stage >= settings.live_config_fail_limit:
            self.retry.update(attempts=self._backoff.n, stage=stage, message=reason, next_retry_in_s=None, parked=True)
            log.warning("camera %s: %s. Stopped retrying after %d attempts so the camera is not locked out; edit the connection (Save and connect) to try again.",
                        self.cam_id, reason[:200], self._same_stage)
            h.on_parked()
            self.stop_evt.wait()  # parked: the thread stays, makes no attempts, and ends only when the worker is stopped or replaced
            return False
        base = health.RETRY_EVERY_S * (10 if cfg else 1)
        delay = self._backoff.next(base, settings.live_retry_max_s * (5 if cfg else 1))
        self.retry.update(attempts=self._backoff.n, stage=stage, message=reason, next_retry_in_s=round(delay, 1), parked=False)
        self.retry_history.append(round(delay, 3))
        log.warning("camera %s: %s; retry %d in %.0f s", self.cam_id, reason[:200], self._backoff.n, delay)
        self.stop_evt.wait(delay)
        return not self.stop_evt.is_set()

    def _recovered(self, now: float) -> None:
        """Frames have been flowing for LIVE_STABLE_S: the camera is back, so the next failure starts the retry delay from the beginning."""
        if self._ok_since is None:
            self._ok_since = now
        elif now - self._ok_since >= settings.live_stable_s and (self._backoff.n or self._same_stage):
            self._backoff.reset()
            self._same_stage, self._last_stage = 0, None
            self.retry.update(attempts=0, stage=None, message="", next_retry_in_s=None, parked=False)

    def perf_summary(self) -> dict:
        """The timing measurements of this camera's pipeline, as plain numbers for the camera health page."""
        p, now = self.perf, time.time()
        last = self.metrics.get("last_read_at")
        return {
            "resolution": p["resolution"], "incoming_fps": p["fps"].per_second(), "last_frame_age_ms": None if not last else round((now - last) * 1000),
            "frame_gaps": p["gaps"].summary(), "read_ms": p["read_ms"].summary(), "read_cpu_ms": p["read_cpu_ms"].summary(),
            "stream_lag_drift_s": p["drift"].summary(),
            "preview": {"build_ms": p["build_ms"].summary(), "jpeg_kb": p["jpeg_kb"].summary(), "pictures_per_s": p["builds"].per_second(),
                        "newest_age_ms": round((now - self.latest_at) * 1000) if self.latest_at else None},
            "recognition": {"submitted": p["submitted"], "processed": self.metrics["frames_processed"], "replaced_by_newer": self.metrics["frames_dropped"],
                            "queue_wait_ms": p["rec_wait_ms"].summary(), "analysis_ms": p["rec_ms"].summary(), "frame_to_result_ms": p["rec_total_ms"].summary()},
            "thread_cpu_pct": {"reader": p["reader_cpu"].pct, "recognition": p["rec_cpu"].pct}}

    def _open_failure_reason(self) -> str:
        if self.kind == "video_file" and resolve_media(self.source) is None:
            return "video file not found"
        if self.kind == "local_device":
            return (f"USB camera device {self.source} could not be opened (not connected, in use by another program, "
                    "or not supported)")
        return "source could not be opened"

    def _set_state(self, online: bool, reason: str = "") -> None:
        """Persist camera status on a real transition and raise a technical event for failure / recovery."""
        if self.connected == online:
            return
        was = self.connected
        self.connected = online
        if not online:
            self.latest = None  # the last picture of a camera that has dropped is not shown as its live view
        with session_factory(system=True) as s:
            cam = s.get(Camera, self.cam_id)
            if not cam or cam.source_type != self.kind:
                return
            cam.status = LIVE_STATUS[self.kind] if online else "offline"
            s.commit()
            hub.publish({"type": "camera", "id": cam.id, "code": cam.code, "status": cam.status}, cam.organization_id)
            if not online:
                service.technical(s, cam, f"Camera disconnected or unreachable ({reason or 'no detail'}); no recognition performed.",
                                  bypass_cooldown=True)
            elif was is False:  # was down, now back
                service.technical(s, cam, "Camera reconnected; recognition resumed.", bypass_cooldown=True)

    def _publish_frame(self, frame) -> None:
        w = frame.shape[1]
        if w > settings.live_preview_max_width:  # the picture shown is built smaller: much less work and data per picture (recognition still gets the full frame)
            s = settings.live_preview_max_width / w
            shown = cv2.resize(frame, (settings.live_preview_max_width, max(1, round(frame.shape[0] * s))), interpolation=cv2.INTER_AREA)
        else:
            shown = frame.copy()
        cv2.rectangle(shown, (0, 0), (shown.shape[1], 24), (0, 0, 160) if self.kind == "video_file" else (0, 110, 0), -1)
        cv2.putText(shown, LABELS[self.kind], (8, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        ok, buf = cv2.imencode(".jpg", shown, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            self.latest, self.latest_at = buf.tobytes(), time.time()
            self.latest_seq += 1
            self.perf["jpeg_kb"].add(len(self.latest) / 1024)
            self.perf["builds"].tick(self.latest_at)

    def _process(self, frame) -> bool:
        try:
            # Look the camera up with a system session (it only finds the camera's organisation), then recognise inside THAT organisation.
            # Recognition in a system session would compare the faces against every organisation's enrolled people.
            with session_factory(system=True) as s:
                org_id = s.scalar(select(Camera.organization_id).where(Camera.id == self.cam_id))
            if org_id is None:
                return True
            with session_factory(org_id=org_id) as s:
                cam = s.get(Camera, self.cam_id)
                if cam and cam.source_type == self.kind and cam.status != "offline":
                    service.recognize_image(s, cam, frame, "live")
            return True
        except Exception as e:  # noqa: BLE001 - log type only; never frames or embeddings
            log.warning("camera %s processing error: %s", self.cam_id, type(e).__name__)
            return False

    def _submit(self, frame, t_read: Optional[float] = None) -> None:
        """Hand the newest frame to the recognition thread; if one is still waiting it is replaced (and counted), never queued up behind.
        The queue carries the time the frame was read, so the delay from reading to result can be measured."""
        item = (time.time() if t_read is None else t_read, frame)
        self.perf["submitted"] += 1
        try:
            self.q.put_nowait(item)
            return
        except queue.Full:
            pass
        try:
            self.q.get_nowait()
        except queue.Empty:
            pass
        self.metrics["frames_dropped"] += 1
        try:
            self.q.put_nowait(item)
        except queue.Full:
            self.metrics["frames_dropped"] += 1

    def _recognise_loop(self) -> None:
        while not self.stop_evt.is_set():
            try:
                t_read, frame = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            with _SLOTS:
                if self.stop_evt.is_set():
                    break
                t0 = time.time()
                ok = self._process(frame)
                t1 = time.time()
                self.metrics["last_process_ms"] = round((t1 - t0) * 1000)
            self.metrics["frames_processed" if ok else "process_errors"] += 1
            self.perf["rec_wait_ms"].add((t0 - t_read) * 1000)  # waiting for the recognition slot
            self.perf["rec_ms"].add((t1 - t0) * 1000)  # the analysis itself
            self.perf["rec_total_ms"].add((t1 - t_read) * 1000)  # from the frame being read to its result: the recognition delay
            self.perf["rec_cpu"].sample()

    # -- main loop
    def run(self) -> None:
        threading.Thread(target=self._recognise_loop, daemon=True, name=f"cam-{self.cam_id}-recognise").start()
        try:
            end = time.time() + settings.live_read_timeout_s + 15
            while self.predecessor is not None and self.predecessor.is_alive() and time.time() < end and not self.stop_evt.is_set():
                self.predecessor.join(0.2)  # the replaced worker finishes its open/read first: never two connections of ours to one camera
            self.predecessor = None
            self._loop()
        except Exception as e:  # noqa: BLE001 - a crashed worker must not take the others down; report and stop
            log.warning("camera %s worker crashed: %s", self.cam_id, type(e).__name__)
            try:
                health.get_tracker(self.cam_id, "server").on_attempt_failed(f"worker error: {type(e).__name__}")
                self._set_state(False, f"worker error: {type(e).__name__}")
            except Exception:  # noqa: BLE001
                pass
        finally:
            self.stop_evt.set()  # also ends the recognition thread
            if self.on_exit:
                self.on_exit(self)

    def _loop(self) -> None:
        h = health.get_tracker(self.cam_id, "server")
        cap = None
        last_proc = last_jpeg = 0.0
        try:
            while not self.stop_evt.is_set():
                h.tick()
                if cap is None:
                    cap, stage, reason = self._connect()
                    if cap is None:
                        if self.stop_evt.is_set() or not self._fail(h, stage, reason):
                            return
                        continue
                    h.on_connected()
                    self._ok_since = None
                    self.perf["gaps"].reset()  # a new connection: its first frame is not "late"
                    self.perf["drift"].reset()
                r0 = self.read_started = time.time()
                c0, w0 = time.thread_time(), time.perf_counter()
                ok, frame = cap.read()
                c1, w1 = time.thread_time(), time.perf_counter()
                if not ok and self.kind == "video_file":  # loop the recording
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = cap.read()
                self.read_started = None
                if not ok:
                    self.metrics["reopens"] += 1
                    cap.release()  # frees the device so a reconnect (or another program) can use it
                    cap = None
                    waited = time.time() - r0
                    if waited >= settings.live_read_timeout_s * 0.9:  # the read ran into its time limit: the stream went silent
                        stage, reason = "stalled", f"no frames for {waited:.0f} s (the read timed out)"
                    else:
                        stage, reason = "closed", "the camera or network closed the stream"
                    if self.stop_evt.is_set() or not self._fail(h, stage, reason, lost=True):
                        return
                    continue
                h.on_frame()
                self.metrics["frames_read"] += 1
                now = time.time()
                self.metrics["last_read_at"] = now
                self._recovered(now)
                pf = self.perf
                pf["read_ms"].add((w1 - w0) * 1000)  # time inside read(): decoding plus any wait for the next frame to arrive
                pf["read_cpu_ms"].add((c1 - c0) * 1000)  # CPU this thread itself spent in read() (decoder threads are not counted)
                pf["fps"].tick(now)
                pf["gaps"].frame(now)
                pf["resolution"] = f"{frame.shape[1]}x{frame.shape[0]}"
                if self.metrics["frames_read"] % 10 == 0:
                    try:
                        pf["drift"].update(now, cap.get(cv2.CAP_PROP_POS_MSEC))
                    except Exception:  # noqa: BLE001 - a source without timestamps simply has no drift figure; measuring must never stop the camera
                        pass
                    lag = pf["drift"].value
                    if lag is not None and lag > settings.live_max_lag_s and now - self._last_lag_reopen >= settings.live_lag_reopen_min_s and self.kind == "ip":
                        # frames are being decoded slower than they arrive: the picture is getting older. Reopening drops the backlog (at most once per live_lag_reopen_min_s).
                        log.warning("camera %s: the stream is %.0f s behind real time; reconnecting to drop the backlog", self.cam_id, lag)
                        self.metrics["lag_reopens"] += 1
                        self._last_lag_reopen = now
                        cap.release()
                        cap = None
                        continue
                self._set_state(True)
                if now - last_jpeg >= 0.2:
                    last_jpeg = now
                    b0 = time.perf_counter()
                    self._publish_frame(frame)
                    pf["build_ms"].add((time.perf_counter() - b0) * 1000)
                if now - last_proc >= 1.0 / max(settings.process_fps, 0.1):
                    last_proc = now
                    self._submit(frame, now)
                pf["reader_cpu"].sample()
                if self.kind == "video_file":
                    self.stop_evt.wait(0.1)
        finally:
            if cap is not None:
                cap.release()  # always release the device/stream, whatever ended the loop
            h.flush()


def probe_devices(max_index: int = 4, skip: Optional[dict[int, str]] = None) -> list[dict]:
    """Which local camera indices can really be opened right now. Indices used by a running worker are not touched."""
    out = []
    for i in range(max_index + 1):
        if skip and i in skip:
            out.append({"index": i, "available": None, "in_use_by": skip[i], "detail": f"in use by {skip[i]}"})
            continue
        cap = open_device(i)
        try:
            if not cap.isOpened():
                out.append({"index": i, "available": False, "detail": "no camera opened at this index"})
                continue
            ok, frame = cap.read()
            if ok and frame is not None:
                h, w = frame.shape[:2]
                out.append({"index": i, "available": True, "width": w, "height": h, "detail": "opened and delivered a frame"})
            else:
                out.append({"index": i, "available": False, "detail": "opened but delivered no frame"})
        finally:
            cap.release()
    return out


class Manager:
    """Owns the workers. Invariants: at most one worker per camera, at most one camera per local USB device."""

    def __init__(self):
        self.workers: dict[int, tuple[tuple, Worker]] = {}
        self.refused: dict[int, str] = {}  # camera id -> why no worker was started (configuration conflict)
        self.devices: dict[int, int] = {}  # local device index -> camera id that holds it (machine-wide)
        self.restarts: dict[int, int] = {}  # camera id -> times the supervisor replaced a dead or stalled worker
        self._pred: dict[int, Worker] = {}  # a worker that was replaced or removed: its successor waits for it to end
        self.cpu = livestats.ProcessCpu()  # whole-server CPU, sampled by the supervisor
        self._sup: Optional[threading.Thread] = None
        self._sup_stop = threading.Event()
        self._lock = threading.Lock()  # guards workers / sync
        self._dev = threading.Lock()  # guards devices; separate so a worker ending can release while sync is joining it

    # -- device claims
    def _claim(self, idx: int, cam_id: int) -> bool:
        with self._dev:
            if self.devices.get(idx, cam_id) != cam_id:
                return False
            self.devices[idx] = cam_id
            return True

    def _release(self, worker: Worker) -> None:
        """Called by a worker thread when it has really ended (its camera handle is closed)."""
        if worker.kind == "local_device":
            with self._dev:
                for idx, cid in list(self.devices.items()):
                    if cid == worker.cam_id:
                        self.devices.pop(idx, None)

    def device_owner(self, index: int) -> Optional[int]:
        with self._dev:
            return self.devices.get(index)

    def _refuse(self, cam_id: int, reason: str) -> None:
        """No worker for this camera: record why in its health and status, without touching any other camera."""
        if self.refused.get(cam_id) == reason:
            return
        self.refused[cam_id] = reason
        t = health.get_tracker(cam_id, "server")
        t.on_attempt_failed(reason)
        t.reconnecting = False  # nothing is retrying: a configuration change is needed
        Worker(cam_id, "local_device", "")._set_state(False, reason)  # never started; reuses the status/technical-event logic

    def sync(self, restart: tuple = ()) -> None:
        """Start/stop workers so they match the configured cameras. Cameras in `restart` get a fresh worker even if their address is unchanged (e.g. the
        administrator pressed Save and connect again). A worker that replaces another waits for it to end, so one camera never has two connections of ours."""
        conflicts: dict[int, str] = {}
        with self._lock:
            desired: dict[int, tuple] = {}
            codes: dict[int, str] = {}
            if settings.live_workers_enabled:
                with session_factory(system=True) as s:
                    codes: dict[int, str] = {}
                    wanted: dict[int, int] = {}  # device index -> first camera (lowest id) that wants it
                    for c in s.scalars(select(Camera).where(Camera.source_type.in_(SERVER_KINDS)).order_by(Camera.id)):
                        if not c.source_url_enc:
                            continue
                        codes[c.id] = c.code
                        src = crypto.decrypt_text(c.source_url_enc)
                        if c.source_type == "local_device":
                            idx = valid_device_index(src)
                            if idx is None:
                                conflicts[c.id] = f"invalid device index {src!r}"
                                continue
                            first = wanted.setdefault(idx, c.id)
                            if first != c.id:
                                conflicts[c.id] = f"USB device {idx} is already assigned to camera {codes[first]}"
                                continue
                        desired[c.id] = (c.source_type, src)
            for cid in list(self.workers):
                if desired.get(cid) != self.workers[cid][0] or cid in restart:
                    w = self.workers.pop(cid)[1]
                    w.stop_evt.set()
                    self._pred[cid] = w
                    if w.kind == "local_device":
                        w.join(timeout=5)  # the device must be released before anything else may open it
            for cid in list(self.refused):
                if cid not in conflicts:
                    self.refused.pop(cid)
            for cid, key in desired.items():
                if cid in self.workers:
                    continue
                if key[0] == "local_device" and not self._claim(int(key[1]), cid):
                    conflicts[cid] = f"USB device {key[1]} is still held by another camera worker"
                    continue
                w = Worker(cid, *key)
                w.code = codes.get(cid, "")
                w.predecessor = self._pred.pop(cid, None)
                w.on_exit = self._release
                self.workers[cid] = (key, w)
                w.start()
        for cid, reason in conflicts.items():  # outside the lock: this touches the database
            self._refuse(cid, reason)

    # -- supervision: a worker thread that died, or one stuck inside a read that never returns, is replaced
    def supervise(self) -> int:
        replaced = 0
        stalled: list[Worker] = []
        with self._lock:
            for cid, (key, w) in list(self.workers.items()):
                if not w.is_alive():
                    self.workers.pop(cid)
                elif w.stalled() and w.kind != "local_device":  # a USB device is held by its thread; replacing would fight over the device
                    self.workers.pop(cid)
                    w.stop_evt.set()  # the stuck thread is abandoned: it ends by itself if its read ever returns
                    self._pred[cid] = w  # the replacement waits for it, so the camera never sees two connections of ours
                    stalled.append(w)
                else:
                    continue
                self.restarts[cid] = self.restarts.get(cid, 0) + 1
                replaced += 1
        for w in stalled:  # outside the lock: this touches the database
            health.get_tracker(w.cam_id, "server").on_lost("camera stream stalled (no data); reconnecting")
            w._set_state(False, "stream stalled; reconnecting")
        if replaced:
            log.warning("supervisor replaced %s camera worker(s)", replaced)
            self.sync()
        return replaced

    def start_supervisor(self) -> None:
        if self._sup and self._sup.is_alive():
            return
        self._sup_stop.clear()

        def loop():
            while not self._sup_stop.wait(max(0.5, settings.live_supervise_s)):
                try:
                    self.cpu.sample()
                    self.supervise()
                except Exception as e:  # noqa: BLE001 - the supervisor itself must never die
                    log.warning("camera supervisor error: %s", type(e).__name__)
        self._sup = threading.Thread(target=loop, daemon=True, name="camera-supervisor")
        self._sup.start()

    def latest_meta(self, cam_id: int) -> Optional[tuple]:
        """(jpeg bytes, sequence number, age in ms) of the newest preview picture, or None when there is no fresh one."""
        item = self.workers.get(cam_id)
        if not item:
            return None
        w = item[1]
        data = w.latest
        if data is None or time.time() - w.latest_at > settings.health_stale_seconds:
            return None
        return data, w.latest_seq, round((time.time() - w.latest_at) * 1000)

    def metrics(self, cam_id: int) -> dict:
        """Pipeline numbers for one camera: frames read / recognised / dropped, restarts, queue bound, and the timing measurements (see livestats.py)."""
        base = {"restarts": self.restarts.get(cam_id, 0), "queue_max": 1, "max_concurrent_recognitions": max(1, settings.live_max_concurrent),
                "server_cpu_pct": self.cpu.pct}
        item = self.workers.get(cam_id)
        if not item:
            return {**base, "worker": "none"}
        w = item[1]
        return {**base, **{k: v for k, v in w.metrics.items()}, "queue_waiting": w.q.qsize(), "perf": w.perf_summary(), "retry": dict(w.retry),
                "worker": "stalled" if w.stalled() else ("parked" if w.retry["parked"] else ("running" if w.is_alive() else "stopped"))}

    def stop_all(self) -> None:
        self._sup_stop.set()
        with self._lock:
            for _, w in self.workers.values():
                w.stop_evt.set()
            for _, w in self.workers.values():
                w.join(timeout=5)
            self.workers.clear()
            self.refused.clear()
        with self._dev:
            self.devices.clear()

    def latest(self, cam_id: int) -> Optional[bytes]:
        item = self.workers.get(cam_id)
        if not item or time.time() - item[1].latest_at > settings.health_stale_seconds:
            return None
        return item[1].latest

    def running(self, cam_id: int) -> bool:
        return cam_id in self.workers

    def claims(self) -> dict[int, str]:
        """device index -> camera code, for devices held by running workers."""
        with self._dev:
            held = dict(self.devices)
        with session_factory(system=True) as s:
            out = {}
            for idx, cid in held.items():
                cam = s.get(Camera, cid)
                out[idx] = cam.code if cam else str(cid)
            return out

manager = Manager()

