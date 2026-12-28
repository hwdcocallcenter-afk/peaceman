"""Camera health, measured from what the camera workers and browser webcam heartbeats actually observe.

Nothing here is simulated: timestamps are set when a frame arrives / a connection opens or drops, uptime is
(seconds the source was connected while being observed) / (seconds observed), and gaps in monitoring
(server stopped, browser page closed) are not counted as either up or down.
"""
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, select

from .config import settings
from .db import Camera, CameraHealth, CameraHealthBucket, Event, session_factory

clock = time.time  # single injection point for tests
FLUSH_EVERY_S = 30.0
RETRY_EVERY_S = 3.0  # keep in step with the worker's reconnect wait


def _dt(ts: Optional[float]) -> Optional[datetime]:
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) if ts else None


def _ts(dt: Optional[datetime]) -> Optional[float]:
    return dt.replace(tzinfo=timezone.utc).timestamp() if dt else None


def iso(ts: Optional[float]) -> Optional[str]:
    return _dt(ts).isoformat() + "Z" if ts else None


class Tracker:
    def __init__(self, cam_id: int, kind: str = "server"):
        self.cam_id, self.kind = cam_id, kind
        self.cap = 15.0 if kind == "webcam" else 30.0  # longer gaps between observations are not counted
        self.lock = threading.RLock()
        self.connected = False
        self.reconnecting = False
        self.last_tick: Optional[float] = None
        self.pend_obs = self.pend_up = 0.0
        self.last_flush = clock()
        self.ever_lost = False
        row = None
        with session_factory(system=True) as s:
            row = s.get(CameraHealth, cam_id)
        self.last_frame_at = _ts(row.last_frame_at) if row else None
        self.last_connected_at = _ts(row.last_connected_at) if row else None
        self.last_disconnected_at = _ts(row.last_disconnected_at) if row else None
        self.last_error = row.last_error if row else None
        self.last_error_at = _ts(row.last_error_at) if row else None
        self.failed_attempts = row.failed_attempts if row else 0
        self.total_failures = row.total_failures if row else 0
        self.total_reconnects = row.total_reconnects if row else 0

    # -- observations
    def tick(self) -> None:
        with self.lock:
            now = clock()
            if self.last_tick is not None:
                dt = now - self.last_tick
                if 0 < dt <= self.cap:
                    self.pend_obs += dt
                    if self.connected:
                        self.pend_up += dt
            self.last_tick = now
            if now - self.last_flush >= FLUSH_EVERY_S:
                self.flush()

    def on_frame(self, mark_connected: bool = False) -> bool:
        """A frame really arrived. Returns True if this recovered a lost connection."""
        recovered = False
        with self.lock:
            if mark_connected and not self.connected:
                recovered = self.on_connected()
            self.tick()
            self.last_frame_at = clock()
        return recovered

    def on_connected(self) -> bool:
        with self.lock:
            self.tick()
            recovered = self.ever_lost and not self.connected
            if recovered:
                self.total_reconnects += 1
            self.connected, self.reconnecting, self.failed_attempts = True, False, 0
            self.last_connected_at = clock()
            self.flush()
            return recovered

    def on_attempt_failed(self, error: str) -> None:
        with self.lock:
            self.tick()
            self.ever_lost = True
            self.connected, self.reconnecting = False, True
            self.failed_attempts += 1
            self.total_failures += 1
            self.last_error, self.last_error_at = error, clock()
            self.flush()

    def on_parked(self) -> None:
        """The worker has stopped retrying (refused login, wrong path): the camera is offline, not 'reconnecting'."""
        with self.lock:
            self.reconnecting = False
            self.flush()

    def on_lost(self, error: str) -> None:
        with self.lock:
            self.tick()
            self.ever_lost = True
            if self.connected:
                self.last_disconnected_at = clock()
            self.connected, self.reconnecting = False, self.kind == "server"
            self.last_error, self.last_error_at = error, clock()
            self.total_failures += 1
            self.flush()

    # -- persistence
    def flush(self) -> None:
        with self.lock, _tlock:
            if _trackers.get(self.cam_id) is not self:
                return  # superseded (source changed): do not resurrect old health rows
            self._flush_locked()

    def _flush_locked(self) -> None:
        with self.lock:
            now = clock()
            obs, up, self.pend_obs, self.pend_up = self.pend_obs, self.pend_up, 0.0, 0.0
            self.last_flush = now
            hour = _dt(now).replace(minute=0, second=0, microsecond=0)
            with session_factory(system=True) as s:
                if not s.get(Camera, self.cam_id):
                    return
                row = s.get(CameraHealth, self.cam_id) or CameraHealth(camera_id=self.cam_id)
                row.last_frame_at, row.last_connected_at = _dt(self.last_frame_at), _dt(self.last_connected_at)
                row.last_disconnected_at, row.last_error = _dt(self.last_disconnected_at), self.last_error
                row.last_error_at, row.failed_attempts = _dt(self.last_error_at), self.failed_attempts
                row.total_failures, row.total_reconnects = self.total_failures, self.total_reconnects
                s.merge(row)
                if obs:
                    b = s.scalars(select(CameraHealthBucket).where(CameraHealthBucket.camera_id == self.cam_id,
                                                                   CameraHealthBucket.hour_start == hour)).first()
                    if not b:
                        b = CameraHealthBucket(camera_id=self.cam_id, hour_start=hour, observed_s=0.0, up_s=0.0)
                        s.add(b)
                    b.observed_s += obs
                    b.up_s += up
                s.commit()

    def uptime(self) -> dict:
        """Uptime over the configured window, from persisted buckets plus not-yet-flushed observations."""
        with self.lock:
            obs, up = self.pend_obs, self.pend_up
            since = _dt(clock() - settings.health_window_hours * 3600)
            with session_factory(system=True) as s:
                for b in s.scalars(select(CameraHealthBucket).where(CameraHealthBucket.camera_id == self.cam_id,
                                                                    CameraHealthBucket.hour_start >= since.replace(minute=0, second=0, microsecond=0))):
                    obs += b.observed_s
                    up += b.up_s
        return {"window_hours": settings.health_window_hours, "observed_seconds": round(obs, 1),
                "percent": round(100.0 * up / obs, 1) if obs > 0 else None}


_trackers: dict[int, Tracker] = {}
_tlock = threading.Lock()


def get_tracker(cam_id: int, kind: str = "server") -> Tracker:
    with _tlock:
        t = _trackers.get(cam_id)
        if t is None or t.kind != kind:
            t = _trackers[cam_id] = Tracker(cam_id, kind)
        return t


def peek_tracker(cam_id: int) -> Optional[Tracker]:
    """The tracker if one exists. Unlike get_tracker it never creates one, so looking at a camera has no side effect."""
    with _tlock:
        return _trackers.get(cam_id)


def reset(cam_id: int) -> None:
    """The camera's source changed: its health history described a different source, so start afresh."""
    with _tlock:
        _trackers.pop(cam_id, None)
    with session_factory(system=True) as s:
        s.execute(delete(CameraHealthBucket).where(CameraHealthBucket.camera_id == cam_id))
        s.execute(delete(CameraHealth).where(CameraHealth.camera_id == cam_id))
        s.commit()


def flush_all() -> None:
    with _tlock:
        ts = list(_trackers.values())
    for t in ts:
        t.flush()


def reset_all_trackers() -> None:
    with _tlock:
        _trackers.clear()


WEBCAM_GRACE_S = 15.0  # a freshly started browser webcam has this long to deliver its first frame


def webcam_delivering(cam: Camera) -> bool:
    """A browser webcam only counts as live while frames really reach the server. 'online' alone (a status flag that
    survives a closed page or a restart) is not proof."""
    t = get_tracker(cam.id, "webcam")
    now = clock()
    if t.last_frame_at is not None and now - t.last_frame_at <= settings.health_stale_seconds:
        return True
    just_started = t.last_connected_at is not None and now - t.last_connected_at <= WEBCAM_GRACE_S
    return just_started and (t.last_frame_at is None or t.last_frame_at < t.last_connected_at)


def server_delivering(cam: Camera) -> bool:
    """A server-read camera (IP / USB) counts as live only while fresh frames keep arriving. 'online' alone is a stored flag."""
    t = get_tracker(cam.id, "server")
    return t.last_frame_at is not None and clock() - t.last_frame_at <= settings.health_stale_seconds


def brief(cam: Camera) -> dict:
    """The few facts the camera wall / dashboard show per camera. Observed values only; nothing for sources without a connection."""
    empty = {"last_frame_at": None, "last_connected_at": None, "last_error": None, "last_error_at": None,
             "reconnect_attempts": 0, "reconnecting": False}
    if cam.source_type in ("simulated", "none") or (cam.source_type in ("ip", "local_device") and not cam.source_url_enc):
        return empty
    t = get_tracker(cam.id, "webcam" if cam.source_type == "webcam" else "server")
    return {"last_frame_at": iso(t.last_frame_at), "last_connected_at": iso(t.last_connected_at), "last_error": t.last_error,
            "last_error_at": iso(t.last_error_at), "reconnect_attempts": t.failed_attempts, "reconnecting": t.reconnecting}


def snapshot(cam: Camera, monitored: bool) -> dict:
    """Health report for one camera. Simulated footage has no connection, so no metrics are reported for it."""
    base = {"id": cam.id, "code": cam.code, "name": cam.name, "branch": cam.branch.name,
            "district": cam.district, "source_type": cam.source_type, "monitor_running": monitored}
    if cam.source_type == "simulated":
        return {**base, "health_state": "demo", "metrics": False,
                "note": "Generated footage: there is no camera connection, so no health metrics exist."}
    if cam.source_type == "none" or (cam.source_type in ("ip", "local_device") and not cam.source_url_enc):
        return {**base, "health_state": "unconfigured", "metrics": False,
                "note": "No camera source is configured for this channel, so there is nothing to monitor."}
    t = get_tracker(cam.id, "webcam" if cam.source_type == "webcam" else "server")
    now = clock()
    age = (now - t.last_frame_at) if t.last_frame_at else None
    observed_any = t.last_connected_at or t.last_error_at or t.last_frame_at
    if cam.source_type != "webcam" and not monitored:
        state = "not_monitored"
    elif t.connected:
        state = "healthy" if age is not None and age <= settings.health_stale_seconds else "no_recent_frames"
    elif t.reconnecting:
        state = "reconnecting"
    elif observed_any:
        state = "offline"
    else:
        state = "not_monitored"
    if cam.status == "offline" and state in ("healthy", "no_recent_frames"):
        state = "offline"  # the camera record says offline (e.g. webcam stopped): never report healthy
    with session_factory(system=True) as s:
        tech = s.scalars(select(Event).where(Event.camera_id == cam.id, Event.outcome == "technical")
                         .order_by(Event.ts.desc())).first()
        tech_d = {"event_id": tech.id, "ts": tech.ts.isoformat() + "Z", "detail": tech.detail} if tech else None
    reconnect = {"state": ("reconnecting" if t.reconnecting else "connected" if t.connected else "idle"),
                 "attempts_since_loss": t.failed_attempts, "retry_every_seconds": RETRY_EVERY_S if t.kind == "server" else None,
                 "successful_reconnects": t.total_reconnects, "total_failures": t.total_failures}
    return {**base, "health_state": state, "metrics": True, "connected": t.connected,
            "last_frame_at": iso(t.last_frame_at), "last_frame_age_seconds": round(age, 1) if age is not None else None,
            "last_connected_at": iso(t.last_connected_at), "last_disconnected_at": iso(t.last_disconnected_at),
            "reconnect": reconnect, "uptime": t.uptime(), "last_error": t.last_error, "last_error_at": iso(t.last_error_at),
            "last_technical_alert": tech_d}





