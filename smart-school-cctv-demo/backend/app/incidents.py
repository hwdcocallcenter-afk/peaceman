"""Camera health incident engine (Phase 1B) - OBSERVE-ONLY.

It watches what the camera workers already measure (health.py trackers) and a plain TCP reachability check of each registered recorder, and keeps a
record of incidents. It sends NOTHING (no SMS, no email, no message of any kind), contacts no camera, logs in to no recorder, and changes no camera,
channel mapping, recorder or health record. Its only writes are its own rows: health_incidents and health_incident_events (+ an audit entry when an
incident opens or closes).

Fault types (one open incident per subject and fault type, enforced by a partial unique index in the database):
  camera_disconnected  the camera has been down without a break for DOWN_GRACE seconds (a shorter drop never becomes an incident)
  camera_unstable      FLAP_COUNT or more reconnects within FLAP_WINDOW seconds
  nvr_unreachable      the recorder's web/RTSP port did not answer for NVR_DOWN_GRACE seconds

Life of an incident (hysteresis, so a camera that flickers does not make a storm of incidents):
  open        -> healthy for RECOVER_STABLE seconds without a break -> recovering ("recovered" is recorded)
  recovering  -> still healthy for CLOSE_HOLD more seconds           -> closed
  recovering  -> down again for DOWN_GRACE seconds                   -> the SAME incident re-opens (flap_count + 1); no new incident, no new notification
A moment where the engine cannot tell (camera not monitored, worker not started, engine still warming up after a start) is "unknown": it never opens, recovers
or closes anything and it breaks any running timer, so gaps are never counted as down or as healthy.

Notifications are a DRY RUN here: when an incident opens, would_notify_at/would_notify_count record once that officers of the camera's group WOULD have been
told (a count only, never a number). A re-opened incident does not count again. Phase 1C may act on it; this phase never does.
"""
import logging
import re
import socket
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, crypto, groups, health, nvr, outbox
from . import db as dbm
from .config import settings
from .db import Camera, HealthIncident, HealthIncidentEvent, NvrDevice

log = logging.getLogger("incidents")
clock = time.time      # WALL clock (UTC): only for what is stored and shown (opened, updated, recovered, closed, last check). A system time change moves these, as it should.
mono = time.monotonic  # MONOTONIC clock: every grace period, hold, window and warm-up is measured with it, so a system time change (a sync, a manual correction) can neither
#                        open an incident early nor hold one back. Both are injection points for tests.

CAMERA_DOWN, CAMERA_UNSTABLE, NVR_DOWN = "camera_disconnected", "camera_unstable", "nvr_unreachable"
KIND_LABEL = {CAMERA_DOWN: "Camera disconnected", CAMERA_UNSTABLE: "Camera connection unstable", NVR_DOWN: "Recorder unreachable"}
UPDATE_MIN_GAP_S = 300.0  # a changed error text is logged as an update at most this often


@dataclass
class Sample:
    bad: bool
    detail: str = ""


@dataclass
class Timers:
    bad_since: Optional[float] = None
    good_since: Optional[float] = None
    last_update: float = 0.0


def _now_dt():
    """The engine's current time as a naive UTC datetime (the same clock that drives the timers, so a test clock moves every timestamp too)."""
    return health._dt(clock())


def clean(text: Optional[str]) -> str:
    """A short, safe description: no address credentials, no long text."""
    s = re.sub(r"//[^/@\s]+@", "//***@", text or "")
    return " ".join(s.split())[:150]


def tcp_probe(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_recorder(d: NvrDevice) -> Sample:
    """Reachability only: can a TCP connection be opened to the recorder's web port or its RTSP port. No login is attempted, so this can never lock an account."""
    for port in dict.fromkeys((d.http_port, d.port)):
        if tcp_probe(d.host, port):
            return Sample(False)
    return Sample(True, f"no answer from {d.host} on ports {d.http_port} and {d.port}")


def recorder_camera_ids(db: Session, d: NvrDevice) -> set[int]:
    """The cameras whose stream address points at this recorder (same host and RTSP port), looked up in the recorder's OWN organisation only: this engine reads with a
    system session that sees every organisation, so a camera of another organisation at the same address must never be taken for this recorder's."""
    out: set[int] = set()
    for c in db.scalars(select(Camera).where(Camera.organization_id == d.organization_id, Camera.source_type == "ip")):
        ident = nvr.identity_of(crypto.decrypt_text(c.source_url_enc)) if c.source_url_enc else None
        if ident and ident[0] == d.host.lower() and ident[1] == d.port and ident[2] == "dahua":
            out.add(c.id)
    return out


def peek_tracker(cam_id: int):
    return health.peek_tracker(cam_id)


class Engine:
    def __init__(self):
        self.started_at: Optional[float] = None      # monotonic
        self.last_tick_at: Optional[float] = None    # monotonic
        self.last_tick_wall: Optional[float] = None  # wall clock, for display only
        self.errors = 0
        self.timers: dict[tuple[str, str], Timers] = {}
        self.reconnects: dict[int, list[tuple[float, int]]] = {}
        self._last_nvr = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.recorder_bad: dict[int, Optional[bool]] = {}  # recorder id -> did its last reachability check fail (None = not checked / switched off)
        self.monitored: Callable[[int], bool] = lambda cam_id: True
        self.recorder_probe: Callable[[NvrDevice], Sample] = probe_recorder

    # -- thread
    def start(self) -> None:
        if not settings.incidents_enabled or (self._thread and self._thread.is_alive()):
            return
        from . import live
        self.monitored = live.manager.running
        self.started_at = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="health-incidents")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.wait(settings.incident_poll_s):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - observing must never take the server down
                self.errors += 1
                log.exception("health incident check failed")

    def status(self) -> dict:
        now = mono()
        warm = self.started_at is not None and now - self.started_at < settings.incident_warmup_s
        return {"mode": "observe_only", "enabled": settings.incidents_enabled, "running": bool(self._thread and self._thread.is_alive()),
                "warming_up": warm, "last_check": health.iso(self.last_tick_wall), "errors": self.errors, "sends_notifications": False,
                "thresholds": {"down_grace_s": settings.incident_down_grace_s, "recover_stable_s": settings.incident_recover_stable_s,
                               "close_hold_s": settings.incident_close_hold_s, "flap_count": settings.incident_flap_count,
                               "flap_window_s": settings.incident_flap_window_s, "nvr_down_grace_s": settings.incident_nvr_down_grace_s,
                               "correlation_window_s": settings.incident_correlation_window_s}}

    # -- one pass
    def tick(self) -> None:
        now = mono()  # timers only; every stored or displayed time is taken from the wall clock at the moment it is written (see _now_dt)
        if self.started_at is None:
            self.started_at = now
        self.last_tick_at, self.last_tick_wall = now, clock()
        judge = now - self.started_at >= settings.incident_warmup_s  # while warming up: watch (baselines) but judge nothing
        with dbm.session_factory(system=True) as db:
            for cam in db.scalars(select(Camera).order_by(Camera.id)):
                try:
                    self._camera(db, cam, now, judge)
                except Exception:  # noqa: BLE001 - one camera's trouble must not stop the others
                    db.rollback()
                    self.errors += 1
                    log.exception("health incident check failed for camera %s", cam.id)
            if now - self._last_nvr >= settings.incident_nvr_check_s:
                self._last_nvr = now
                for d in db.scalars(select(NvrDevice).order_by(NvrDevice.id)):
                    try:
                        self._recorder(db, d, now, judge)
                    except Exception:  # noqa: BLE001
                        db.rollback()
                        self.errors += 1
                        log.exception("recorder reachability check failed for %s", d.id)
            if judge:
                try:
                    self.correlate(db)
                except Exception:  # noqa: BLE001
                    db.rollback()
                    self.errors += 1
                    log.exception("incident correlation failed")
                if outbox.enabled():  # Phase 2a dry run: plan the messages these incidents call for (nothing is sent)
                    try:
                        outbox.box.plan(db, now, _now_dt(), self.recorder_bad)
                    except Exception:  # noqa: BLE001 - messaging must never stop the engine
                        db.rollback()
                        self.errors += 1
                        log.exception("sms planning failed")

    # -- what is observed
    def camera_sample(self, cam: Camera) -> Optional[Sample]:
        """Down, healthy, or None when the engine cannot tell (never monitored, no worker, nothing observed yet)."""
        if cam.source_type not in ("ip", "local_device") or not cam.source_url_enc:
            return None  # simulated, browser webcam (driven by a page), or no source configured: not a connection this engine can judge
        if not self.monitored(cam.id):
            return None
        t = peek_tracker(cam.id)
        if t is None:
            return None
        with t.lock:
            connected, reconnecting, last_frame, err = t.connected, t.reconnecting, t.last_frame_at, t.last_error
            seen = t.last_connected_at or t.last_error_at or t.last_frame_at
        if connected:
            age = health.clock() - last_frame if last_frame else None
            if age is not None and age <= settings.health_stale_seconds:
                return Sample(False)
            return Sample(True, "connected but no frames" + (f" for {int(age)}s" if age is not None else ""))
        if reconnecting or seen:
            return Sample(True, clean(err) or "no connection")
        return None

    def _flapping(self, cam: Camera, now: float) -> Optional[Sample]:
        t = peek_tracker(cam.id)
        if t is None:
            self.reconnects.pop(cam.id, None)
            return None
        with t.lock:
            n = t.total_reconnects
        hist = self.reconnects.setdefault(cam.id, [])
        hist.append((now, n))
        while len(hist) > 1 and hist[1][0] <= now - settings.incident_flap_window_s:
            hist.pop(0)
        recent = n - hist[0][1]
        return Sample(recent >= settings.incident_flap_count, f"{recent} reconnects in the last {int(settings.incident_flap_window_s // 60)} minutes")

    def _camera(self, db: Session, cam: Camera, now: float, judge: bool) -> None:
        label = f"{cam.code} {cam.name}".strip()
        down = self.camera_sample(cam)
        flap = self._flapping(cam, now) if down is not None else None
        if not judge:
            return
        self.advance(db, now, cam.organization_id, f"camera:{cam.id}", CAMERA_DOWN, down, settings.incident_down_grace_s, label, camera_id=cam.id)
        self.advance(db, now, cam.organization_id, f"camera:{cam.id}", CAMERA_UNSTABLE, flap, 0.0, label, camera_id=cam.id)

    def _recorder(self, db: Session, d: NvrDevice, now: float, judge: bool) -> None:
        sample = self.recorder_probe(d) if d.enabled else None  # a recorder switched off ("disconnected") is not expected to answer
        self.recorder_bad[d.id] = None if sample is None else sample.bad
        if judge:
            self.advance(db, now, d.organization_id, f"nvr:{d.id}", NVR_DOWN, sample, settings.incident_nvr_down_grace_s, d.name, nvr_id=d.id)

    # -- the state machine
    def advance(self, db: Session, now: float, org_id: int, key: str, kind: str, sample: Optional[Sample], grace: float, label: str,
                camera_id: Optional[int] = None, nvr_id: Optional[int] = None) -> None:
        tm = self.timers.setdefault((key, kind), Timers())
        if sample is None:  # cannot tell: no claim either way, and a gap never joins two stretches together
            tm.bad_since = tm.good_since = None
            return
        inc = db.scalars(select(HealthIncident).where(HealthIncident.subject_key == key, HealthIncident.kind == kind,
                                                      HealthIncident.closed_at.is_(None), HealthIncident.organization_id == org_id)).first()
        if sample.bad:
            tm.good_since = None
            if tm.bad_since is None:
                tm.bad_since = now
            if now - tm.bad_since < grace:
                return
            if inc is None:
                self._open(db, org_id, key, kind, label, sample, camera_id, nvr_id)
                tm.last_update = now
                return
            inc.last_bad_at = _now_dt()
            if inc.state == "recovering":
                inc.state, inc.recovered_at = "open", None
                inc.flap_count += 1
                self._event(db, inc, "reopened", f"down again after recovering (flap {inc.flap_count}): {sample.detail}")
                tm.last_update = now
            elif sample.detail and sample.detail != _tail(inc.summary) and now - tm.last_update >= UPDATE_MIN_GAP_S:
                inc.summary = _summary(kind, label, sample.detail)
                self._event(db, inc, "updated", sample.detail)
                tm.last_update = now
            else:
                db.commit()
            return
        tm.bad_since = None
        if tm.good_since is None:
            tm.good_since = now
        if inc is None:
            return
        held = now - tm.good_since
        if inc.state == "open" and held >= settings.incident_recover_stable_s:
            inc.state, inc.recovered_at = "recovering", _now_dt()
            self._event(db, inc, "recovered", f"healthy for {int(held)}s")
            if kind == NVR_DOWN:
                self._tell_children(db, inc, f"recorder outage #{inc.id} ({label}) recovered; this camera is still being watched until it recovers too")
        elif inc.state == "recovering" and held >= settings.incident_recover_stable_s + settings.incident_close_hold_s:
            inc.state, inc.closed_at = "closed", _now_dt()
            self._event(db, inc, "closed", f"healthy for {int(held)}s; open {_duration(inc)}")
            audit.log(db, "system", "", f"health incident #{inc.id} closed", None, f"{KIND_LABEL[kind]}: {label}; flaps={inc.flap_count}", org_id=org_id)
            if kind == NVR_DOWN:
                self._tell_children(db, inc, f"recorder outage #{inc.id} ({label}) is closed; if this camera is still down it now counts on its own")
            log.info("[observe-only] incident #%d closed: %s - %s", inc.id, KIND_LABEL[kind], label)

    def _open(self, db: Session, org_id: int, key: str, kind: str, label: str, sample: Sample, camera_id: Optional[int], nvr_id: Optional[int]) -> None:
        inc = HealthIncident(organization_id=org_id, kind=kind, subject_key=key, camera_id=camera_id, nvr_id=nvr_id, subject_label=label[:120], state="open",
                             opened_at=_now_dt(), last_bad_at=_now_dt(), summary=_summary(kind, label, sample.detail))
        inc.would_notify_at, inc.would_notify_count = _now_dt(), self._would_notify(db, camera_id, nvr_id)
        db.add(inc)
        try:
            db.flush()
        except IntegrityError:  # another writer opened it first: the database allows one open incident per subject and fault type
            db.rollback()
            return
        db.add(HealthIncidentEvent(organization_id=org_id, incident_id=inc.id, ts=_now_dt(), event="opened", detail=sample.detail[:300]))
        db.commit()
        audit.log(db, "system", "", f"health incident #{inc.id} opened", None, f"{KIND_LABEL[kind]}: {label}", org_id=org_id)
        log.info("[observe-only] incident #%d opened: %s - %s. Would notify %d officer(s); NOTHING is sent.", inc.id, KIND_LABEL[kind], label, inc.would_notify_count)

    # -- correlation: a recorder outage and the camera incidents it caused
    def correlate(self, db: Session) -> None:
        """Attach camera-disconnection incidents to the confirmed recorder outage they belong to. A camera incident is attached when it is open, has no cause yet, shows a
        stream of THAT recorder (same organisation), and opened no earlier than the correlation window before the recorder incident (a camera that was down long before
        the recorder failed stays independent). Camera incidents keep their own lifecycle; only how they are counted and shown changes. Works in any order: camera incidents
        that opened first are attached when the recorder incident opens, ones that open later are attached on the next pass."""
        parents = db.scalars(select(HealthIncident).where(HealthIncident.kind == NVR_DOWN, HealthIncident.closed_at.is_(None), HealthIncident.state == "open")
                             .order_by(HealthIncident.id)).all()
        for p in parents:
            d = db.get(NvrDevice, p.nvr_id) if p.nvr_id else None
            if d is None or d.organization_id != p.organization_id:
                continue
            ids = recorder_camera_ids(db, d)
            if not ids:
                continue
            floor = p.opened_at - timedelta(seconds=settings.incident_correlation_window_s)
            kids = db.scalars(select(HealthIncident).where(HealthIncident.kind == CAMERA_DOWN, HealthIncident.closed_at.is_(None), HealthIncident.parent_incident_id.is_(None),
                                                           HealthIncident.organization_id == p.organization_id, HealthIncident.camera_id.in_(ids),
                                                           HealthIncident.opened_at >= floor).order_by(HealthIncident.id)).all()
            linked = [k for k in kids if self.link(db, p, k)]
            if linked:
                total = db.scalar(select(func.count()).select_from(HealthIncident).where(HealthIncident.parent_incident_id == p.id))
                self._event(db, p, "updated", f"{len(linked)} camera(s) affected: {', '.join(k.subject_label.split()[0] for k in linked)} ({total} in all)")

    def link(self, db: Session, parent: HealthIncident, child: HealthIncident) -> bool:
        """Make `parent` (a recorder outage) the cause of `child` (a camera disconnection). Refused, changing nothing, unless: parent is an open recorder incident, child is an open
        camera-disconnection incident without a cause yet, both belong to the same organisation, and they are different rows. A child never gets a second parent."""
        if (parent.id == child.id or parent.kind != NVR_DOWN or child.kind != CAMERA_DOWN or parent.closed_at is not None or child.closed_at is not None
                or child.parent_incident_id is not None or parent.organization_id != child.organization_id):
            return False
        child.parent_incident_id = parent.id
        self._event(db, child, "updated", f"caused by recorder outage #{parent.id} ({parent.subject_label})")
        audit.log(db, "system", "", f"health incident #{child.id} linked to #{parent.id}", None,
                  f"{child.subject_label} is affected by the recorder outage of {parent.subject_label}", org_id=child.organization_id)
        return True

    def _tell_children(self, db: Session, parent: HealthIncident, text_: str) -> None:
        for k in db.scalars(select(HealthIncident).where(HealthIncident.parent_incident_id == parent.id, HealthIncident.closed_at.is_(None)).order_by(HealthIncident.id)):
            self._event(db, k, "updated", text_)

    def _event(self, db: Session, inc: HealthIncident, event: str, detail: str) -> None:
        db.add(HealthIncidentEvent(organization_id=inc.organization_id, incident_id=inc.id, ts=_now_dt(), event=event, detail=detail[:300]))
        db.commit()

    def _would_notify(self, db: Session, camera_id: Optional[int], nvr_id: Optional[int]) -> int:
        """How many officers a camera-fault notification would reach (names stay unread, numbers stay encrypted). A recorder outage counts the officers of its cameras."""
        if camera_id is not None:
            return len(groups.eligible_recipients(db, camera_id, "fault"))
        d = db.get(NvrDevice, nvr_id) if nvr_id else None
        if d is None:
            return 0
        return len({r["officer_id"] for cid in recorder_camera_ids(db, d) for r in groups.eligible_recipients(db, cid, "fault")})


def _summary(kind: str, label: str, detail: str) -> str:
    return f"{KIND_LABEL[kind]}: {label}" + (f" - {detail}" if detail else "")


def _tail(summary: str) -> str:
    return summary.split(" - ", 1)[1] if " - " in summary else ""


def _duration(inc: HealthIncident) -> str:
    s = int((_now_dt() - inc.opened_at).total_seconds())
    return f"{s // 3600}h {s % 3600 // 60}m" if s >= 3600 else f"{s // 60}m {s % 60}s"


engine = Engine()


# ---------------------------------------------------------------- read-only API
def incident_d(i: HealthIncident, events: Optional[list] = None, parent: Optional[HealthIncident] = None, children: Optional[list] = None) -> dict:
    covered = parent is not None and parent.closed_at is None and i.closed_at is None  # the recorder outage is still going, so this camera is part of it
    d = {"id": i.id, "kind": i.kind, "kind_label": KIND_LABEL.get(i.kind, i.kind), "subject": i.subject_label, "camera_id": i.camera_id, "nvr_id": i.nvr_id,
         "state": i.state, "opened_at": health.iso(_ts(i.opened_at)), "last_bad_at": health.iso(_ts(i.last_bad_at)), "recovered_at": health.iso(_ts(i.recovered_at)),
         "closed_at": health.iso(_ts(i.closed_at)), "flap_count": i.flap_count, "summary": i.summary, "mode": i.mode,
         "duration_s": int(((i.closed_at or _now_dt()) - i.opened_at).total_seconds()), "would_notify_at": health.iso(_ts(i.would_notify_at)),
         "would_notify_count": i.would_notify_count, "notification_sent": False,
         "parent_id": i.parent_incident_id, "parent_subject": parent.subject_label if parent else None, "covered_by_parent": covered}
    if children is not None:
        d["affected_camera_count"] = len(children)
        d["affected_cameras"] = [{"incident_id": k.id, "camera_id": k.camera_id, "subject": k.subject_label, "state": k.state, "closed": k.closed_at is not None} for k in children]
    if events is not None:
        d["events"] = [{"ts": health.iso(_ts(e.ts)), "event": e.event, "detail": e.detail} for e in events]
    return d


def describe(db: Session, rows: list, with_events: bool = False) -> list[dict]:
    """The rows as dictionaries, each with its recorder outage (parent) or its affected cameras (children)."""
    ids = [r.id for r in rows]
    kids: dict[int, list] = {}
    if ids:
        for k in db.scalars(select(HealthIncident).where(HealthIncident.parent_incident_id.in_(ids)).order_by(HealthIncident.id)):
            kids.setdefault(k.parent_incident_id, []).append(k)
    pids = {r.parent_incident_id for r in rows if r.parent_incident_id}
    parents = {p.id: p for p in db.scalars(select(HealthIncident).where(HealthIncident.id.in_(pids)))} if pids else {}
    out = []
    for r in rows:
        ev = db.scalars(select(HealthIncidentEvent).where(HealthIncidentEvent.incident_id == r.id).order_by(HealthIncidentEvent.id)).all() if with_events else None
        out.append(incident_d(r, ev, parents.get(r.parent_incident_id), kids.get(r.id, []) if r.kind == NVR_DOWN else None))
    return out


def headline(db: Session) -> dict:
    """Open-incident counts that do not count one outage twice: a camera incident whose recorder outage is still open is part of that outage, not a count of its own.
    open_total is the number of root causes; open_raw_total is every open incident; the cameras inside an outage are counted apart."""
    open_rows = db.scalars(select(HealthIncident).where(HealthIncident.closed_at.is_(None))).all()
    open_ids = {i.id for i in open_rows}
    covered = [i for i in open_rows if i.parent_incident_id in open_ids]
    roots = [i for i in open_rows if i.parent_incident_id not in open_ids]
    by_kind: dict[str, int] = {}
    for i in roots:
        by_kind[i.kind] = by_kind.get(i.kind, 0) + 1
    return {"open_total": len(roots), "open_by_kind": by_kind, "open_raw_total": len(open_rows), "correlated_cameras": len(covered)}


def _ts(dt):
    return health._ts(dt)


def build_router(require_user, get_db) -> APIRouter:
    r = APIRouter(tags=["health-incidents"])

    @r.get("/api/health-incidents/status")
    def status(db: Session = Depends(get_db), _: str = Depends(require_user)):
        return {**engine.status(), **headline(db)}

    @r.get("/api/health-incidents")
    def list_incidents(state: str = "open", kind: Optional[str] = None, camera_id: Optional[int] = None, limit: int = 100,
                       db: Session = Depends(get_db), _: str = Depends(require_user)):
        q = select(HealthIncident).order_by(HealthIncident.id.desc()).limit(max(1, min(limit, 500)))
        if state == "open":
            q = q.where(HealthIncident.closed_at.is_(None))
        elif state == "closed":
            q = q.where(HealthIncident.closed_at.is_not(None))
        elif state != "all":
            raise HTTPException(422, "state must be open, closed or all")
        if kind:
            q = q.where(HealthIncident.kind == kind)
        if camera_id is not None:
            q = q.where(HealthIncident.camera_id == camera_id)
        return describe(db, db.scalars(q).all())

    @r.get("/api/health-incidents/{iid}")
    def one(iid: int, db: Session = Depends(get_db), _: str = Depends(require_user)):
        i = db.get(HealthIncident, iid)
        if i is None:
            raise HTTPException(404, "Incident not found.")
        return describe(db, [i], with_events=True)[0]

    return r
