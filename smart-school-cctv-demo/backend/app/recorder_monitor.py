"""Live recorder (NVR/DVR) reachability, so no screen ever shows a recorder as online because of an old stored value.

How it works (Option A, approved 2026-11-06):
  * One background thread probes every ENABLED recorder in turn, every RECORDER_PROBE_INTERVAL_S. A probe only opens a TCP connection to the
    recorder's web port and its RTSP port (RECORDER_PROBE_TIMEOUT_S each). It never logs in, so it can never lock the recorder's account.
  * Results live in memory only. This module NEVER writes to the database: it reads the recorder list with a read-only query and nothing else.
    Cameras, channel mappings, credentials, recordings and connection settings are never touched.
  * A manual "Check" / "Discover" by an administrator also feeds its result in (record_check), because it is a fresh, verified observation.
  * connection_state() is the ONLY place that decides what a recorder's status is. Every API answer that shows a recorder status uses it.

States: online | offline | unreachable | unknown | disabled (see connection_state). The stored nvr_devices.status is reported separately as "last known".
"""
import logging
import socket
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable, Optional

from .config import settings

log = logging.getLogger("app.recorder_monitor")


@dataclass
class ProbeState:
    last_probe_at: Optional[float] = None    # wall-clock time of the newest observation (probe or manual check)
    last_ok: Optional[bool] = None           # did the newest observation reach the recorder
    failures: int = 0                        # consecutive observations that did not reach it
    last_success_at: Optional[float] = None  # newest observation that reached it
    message: str = ""
    source: str = "none"                     # probe | manual_check
    service: Optional[str] = None            # last manual check result for the recorder's service: ok | login_refused | error (None = never checked)
    service_message: str = ""


def tcp_reachable(host: str, ports: tuple, timeout: float) -> tuple[bool, str]:
    """True when any of the ports accepts a TCP connection. No data is sent and no login is attempted."""
    last = ""
    for port in ports:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True, ""
        except socket.gaierror:
            return False, f"the address {host} could not be found"
        except OSError as e:  # timeout, refused, reset, no route
            last = type(e).__name__
    plist = " and ".join(str(p) for p in ports)
    return False, f"no answer from {host} on port{'s' if len(ports) > 1 else ''} {plist}" + (f" ({last})" if last else "")


def _iso(t: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


class RecorderMonitor:
    def __init__(self, probe: Optional[Callable[[str, tuple, float], tuple[bool, str]]] = None, clock: Callable[[], float] = time.time,
                 list_recorders: Optional[Callable[[], list]] = None):
        self.probe = probe or tcp_reachable
        self.clock = clock
        self.list_recorders = list_recorders or _enabled_recorders
        self._state: dict[int, ProbeState] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.errors = 0
        self.cycles = 0

    # ---- observations
    def record(self, nvr_id: int, ok: bool, message: str = "", source: str = "probe", at: Optional[float] = None) -> None:
        now = self.clock() if at is None else at
        with self._lock:
            st = self._state.setdefault(nvr_id, ProbeState())
            st.last_probe_at, st.last_ok, st.message, st.source = now, ok, message[:300], source
            if ok:
                st.failures, st.last_success_at = 0, now
            else:
                st.failures += 1

    def record_check(self, nvr_id: int, result: dict) -> None:
        """A manual Check / Discover result (nvr.check_device). A login refusal or API error means the recorder ANSWERED (it is reachable) but its
        service is unusable; a network failure counts like a failed probe. A blocked check (not tried) tells nothing and is ignored."""
        if result.get("blocked"):
            return
        stage, msg = result.get("stage"), str(result.get("message", ""))
        if stage == "network":
            self.record(nvr_id, False, msg, source="manual_check")
            return
        self.record(nvr_id, True, "" if stage == "ok" else msg, source="manual_check")
        with self._lock:
            st = self._state[nvr_id]
            st.service = "ok" if stage == "ok" else "login_refused" if stage == "auth" else "error"
            st.service_message = msg[:300]

    def forget(self, nvr_id: int) -> None:
        """The recorder's address or login changed, or it was removed: earlier observations no longer describe it."""
        with self._lock:
            self._state.pop(nvr_id, None)

    def snapshot(self, nvr_id: int) -> Optional[ProbeState]:
        with self._lock:
            st = self._state.get(nvr_id)
            return replace(st) if st else None

    # ---- the loop
    def probe_once(self) -> int:
        """Probe every enabled recorder once, one at a time. Returns how many were probed. Never raises."""
        n = 0
        try:
            recs = self.list_recorders()
        except Exception as e:  # noqa: BLE001 - a database hiccup must not stop the monitor
            self.errors += 1
            log.warning("recorder monitor could not list recorders: %s", type(e).__name__)
            return 0
        for r in recs:
            if self._stop.is_set():
                break
            try:
                ok, msg = self.probe(r["host"], tuple(dict.fromkeys((r["http_port"], r["port"]))), settings.recorder_probe_timeout_s)
            except Exception as e:  # noqa: BLE001 - one bad recorder never stops the others
                self.errors += 1
                ok, msg = False, f"the probe failed ({type(e).__name__})"
            self.record(r["id"], ok, msg)
            n += 1
        self.cycles += 1
        return n

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                try:
                    self.probe_once()
                except Exception as e:  # noqa: BLE001 - the loop itself must never die
                    self.errors += 1
                    log.warning("recorder monitor error: %s", type(e).__name__)
                self._stop.wait(max(5.0, settings.recorder_probe_interval_s))

        self._thread = threading.Thread(target=loop, daemon=True, name="recorder-monitor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2 * settings.recorder_probe_timeout_s + 1)
        self._thread = None

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())


def _enabled_recorders() -> list[dict]:
    """Read-only: id and address of every enabled recorder, across organisations (reachability is not tenant data). Nothing is written."""
    from sqlalchemy import select
    from .db import NvrDevice, session_factory
    with session_factory(system=True) as s:
        rows = s.execute(select(NvrDevice.id, NvrDevice.host, NvrDevice.port, NvrDevice.http_port).where(NvrDevice.enabled.is_(True)).order_by(NvrDevice.id)).all()
        s.rollback()  # nothing was changed; make that explicit
    return [{"id": i, "host": h, "port": p, "http_port": hp} for i, h, p, hp in rows]


monitor = RecorderMonitor()


def connection_state(d, mon: Optional[RecorderMonitor] = None, now: Optional[float] = None) -> dict:
    """THE status of a recorder. `d` needs id, enabled, status, status_message and last_checked_at (an NvrDevice row).
    Never 'online' unless a fresh observation reached the recorder; the stored status is only reported as last_known."""
    mon = mon or monitor
    now = mon.clock() if now is None else now
    stored_at = d.last_checked_at.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if getattr(d, "last_checked_at", None) else None
    last_known = {"status": d.status, "checked_at": stored_at, "source": "manual_check", "message": d.status_message or ""}

    def out(state: str, status: str, message: str, st: Optional[ProbeState], stale: bool = False) -> dict:
        conn = {"state": state, "source": st.source if st else "none", "checked_at": _iso(st.last_probe_at) if st else None,
                "last_success_at": _iso(st.last_success_at) if st else None, "consecutive_failures": st.failures if st else 0,
                "stale": stale, "message": message}
        return {"status": status, "connection": conn, "last_known": last_known}

    if not d.enabled:
        return out("disabled", "disabled", "Disconnected by an administrator; not checked.", None)
    st = mon.snapshot(d.id)
    if st is None or st.last_probe_at is None:
        return out("unknown", "unknown", "Not checked since the server started.", None)
    if now - st.last_probe_at > settings.recorder_stale_after_s:
        return out("unknown", "unknown", "The status check has not reported recently, so the current state is not known.", st, stale=True)
    if st.failures >= max(1, settings.recorder_down_after):
        return out("unreachable", "unreachable", st.message or "The recorder does not answer on the network.", st)
    if st.service in ("login_refused", "error"):
        return out("offline", st.service, st.service_message or "The recorder answers but its service cannot be used.", st)
    if st.last_success_at is None:  # failures so far, but fewer than RECORDER_DOWN_AFTER, and never reached since the server started
        return out("unknown", "unknown", st.message or "Not confirmed yet.", st)
    msg = "Reachable on the network." if st.failures == 0 else f"Reachable, but the last check failed ({st.message}); confirming."
    return out("online", "online", msg, st)
