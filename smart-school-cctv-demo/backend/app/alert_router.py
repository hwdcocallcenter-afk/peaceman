"""Recognition-alert routing to the officers of the camera's group (Phase A: schema and DRY-RUN routing). Approved 2026-11-06.

WHAT THIS MODULE DOES NOT DO: it never sends anything. There is no SMS call, no email, no provider, no network access and no officer location. In "dry_run" it only records who
WOULD be told. Live delivery does not exist in this version (it waits for legal review and a separate approval), and the existing recipient list / e-mail (notify.dispatch) is
untouched: policy "legacy_only".

THE ACCOUNTABILITY RULE: every alert gets exactly ONE alert_routing row (unique alert_id), so no alert is silently lost. The outcome says who is responsible or why nobody is:
    routed                           one or more eligible officers were planned (their rows are in notification_outbox, status "dry_run")
    unassigned_no_group              the camera that generated the alert belongs to no group
    blocked_group_inactive           the camera's group is deactivated
    unassigned_no_eligible_officer   the group has no active officer holding the recognition permission
    disabled                         routing is switched off by configuration (ALERT_ROUTING_MODE=off, the default)
    not_applicable                   not an alert that notifies anyone (unidentified face, technical event, demo footage, sample or lab-test record)
The three "unassigned/blocked" outcomes are listed for management (GET /api/alert-routing/unassigned). A routing decision and its deliveries are written in ONE transaction: an
alert is either fully routed or has no row yet (and is picked up by the sweeper), never half-routed.

Rules: the group is resolved ONLY from the camera that generated the alert (a cross-site alert goes to that camera's group, nothing else); an alert never goes to an unrelated
group; organisation boundaries are enforced by the organisation-scoped session and re-checked on every officer; officer availability is NOT assumed from missing data (no duty
data exists, so duty is "not evaluated" and the delivery says so); phone numbers are never read here; the SMS text uses the person CODE, never the name.
"""
import logging
import threading
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, groups, notify, outbox
from .config import settings
from .db import Alert, AlertResponse, AlertRouting, Camera, CameraGroup, CameraGroupMember, NotificationOutbox, Officer, session_factory, utcnow

log = logging.getLogger("app.alert_router")

OUTCOMES = ("routed", "unassigned_no_group", "blocked_group_inactive", "unassigned_no_eligible_officer", "disabled", "not_applicable")
UNASSIGNED = ("unassigned_no_group", "blocked_group_inactive", "unassigned_no_eligible_officer")
LABEL = {
    "routed": "Routed to the group's officers", "unassigned_no_group": "UNASSIGNED: the camera has no group", "blocked_group_inactive": "UNASSIGNED: the camera's group is inactive",
    "unassigned_no_eligible_officer": "UNASSIGNED: no eligible officer in the group", "disabled": "Routing is switched off", "not_applicable": "Does not notify anyone",
    "not_recorded": "No routing record",
}
SWEEP_S = 60.0          # how often the sweeper looks for alerts that have no routing row yet
SWEEP_MIN_AGE_S = 30.0  # leave a brand-new alert to the inline call first
SWEEP_WINDOW = timedelta(hours=24)


def requested_mode() -> str:
    return settings.alert_routing_mode


def mode() -> str:
    """off | dry_run. Anything else (including "live", which does not exist) is off: fail closed."""
    return "dry_run" if settings.alert_routing_mode == "dry_run" else "off"


def applicable(alert: Alert, camera: Optional[Camera]) -> tuple[bool, str]:
    """Is this an alert that notifies anyone? The same conditions the existing notification path uses, so routing never covers more than it does."""
    e = alert.event
    if alert.kind not in notify.IDENTITY_KINDS:
        return False, "an unidentified face or technical event notifies nobody (an unknown person is never treated as suspicious)"
    if e.student_id is None:
        return False, "no registered person is attached to this alert"
    if e.input_source == "sample":
        return False, "seeded sample record"
    if e.input_source == "lab-test":
        return False, "recognition lab test, not a real detection"
    if camera is not None and e.input_source == "live" and camera.source_type in ("simulated", "video_file"):
        return False, "demo footage never reaches officers"
    return True, ""


def render_text(alert: Alert, camera: Camera, site: str) -> str:
    """Somali + English, the person CODE only (never the name), local time. No phone number, no link. A candidate, not proof."""
    code = outbox.safe(alert.event.student.student_code, 24)
    cam = outbox.safe(f"{camera.code} {camera.name}", 40)
    where = outbox.safe(site, 30)
    when = outbox.local_time(alert.event.ts)
    return (f"CCTV #{alert.id}: Fadlan xaqiiji: {code} ayaa laga arkay {cam}, {where}, {when}. Waa musharax, ma aha caddayn.\n"
            f"CCTV #{alert.id}: Possible match {code} at {cam}, {where}, {when}. A candidate, not proof: please verify before acting.")


def _why_no_eligible(rows: list) -> str:
    if not rows:
        return "no officer is assigned to this group"
    inactive = sum(1 for _a, o in rows if not o.active)
    no_perm = sum(1 for a, o in rows if o.active and not a.receive_recognition)
    return f"{len(rows)} officer(s) are assigned to this group but none is eligible (inactive: {inactive}; without the recognition permission: {no_perm})"


def route_alert(alert_id: int, org_id: int) -> Optional[dict]:
    """Decide and record the responsibility outcome of one alert. Idempotent: returns None when the alert already has one. Never contacts anyone."""
    with session_factory(org_id=org_id) as db:
        if db.scalar(select(AlertRouting.id).where(AlertRouting.alert_id == alert_id)) is not None:
            return None
        alert = db.get(Alert, alert_id)
        if alert is None or alert.organization_id != org_id:
            return None
        e = alert.event
        cam = db.get(Camera, e.camera_id)
        m = mode()
        ok, why = applicable(alert, cam)
        rows: list = []
        group: Optional[CameraGroup] = None
        planned: list = []
        if not ok:
            outcome, reason = "not_applicable", why
        elif m == "off":
            outcome, reason = "disabled", "alert routing is switched off by configuration (ALERT_ROUTING_MODE=off); no officer was assigned by this system"
        else:
            member = db.scalar(select(CameraGroupMember).where(CameraGroupMember.camera_id == e.camera_id))
            group = db.get(CameraGroup, member.group_id) if member is not None else None
            if group is not None and group.organization_id != alert.organization_id:
                group = None  # defence in depth: a group of another organisation is never used
            if group is None:
                outcome, reason = "unassigned_no_group", f"the camera {cam.code if cam else e.camera_id} that generated this alert belongs to no camera group"
            elif not group.active:
                outcome, reason = "blocked_group_inactive", f'the camera group "{group.name}" is deactivated'
            else:
                rows = groups.group_assignments(db, group.id)
                planned = [(a, o) for a, o in rows if a.receive_recognition and o.active and o.organization_id == alert.organization_id]
                if not planned:
                    outcome, reason = "unassigned_no_eligible_officer", f'group "{group.name}": ' + _why_no_eligible(rows)
                else:
                    outcome, reason = "routed", f'group "{group.name}": {len(planned)} officer(s) planned; duty and availability are not evaluated (no duty data exists)'
        site = e.observed_branch.name if e.observed_branch is not None else ""
        db.add(AlertRouting(alert_id=alert.id, camera_id=e.camera_id, group_id=group.id if group is not None else None, outcome=outcome, mode=m, reason=reason[:300],
                            planned_count=len(planned)))
        body_cache = render_text(alert, cam, site) if planned else ""
        for a, o in planned:
            db.add(NotificationOutbox(organization_id=alert.organization_id, incident_id=None, alert_id=alert.id, group_id=group.id, officer_id=o.id,
                                      recipient_label=o.full_name[:120], role="leader" if a.is_leader else "group", kind="alert", dedupe_key=f"a{alert.id}:alert:{o.id}",
                                      body=body_cache, segments=outbox.count_segments(body_cache), status="dry_run", provider="dry_run",
                                      reason="dry run: nothing was sent; duty not evaluated; SMS consent is checked only for real sending"))
        try:
            db.commit()  # the routing row and every delivery row together: all or nothing
        except IntegrityError:
            db.rollback()
            return None  # another thread decided first
        audit.log(db, "system", "", f"alert {alert.id} routing: {outcome}", None, f"{reason}; officers planned: {len(planned)}; mode={m}")
        return {"alert_id": alert.id, "outcome": outcome, "planned": len(planned)}


def route_safely(alert_id: int, org_id: int) -> None:
    """Called right after an alert is stored. It must never raise or slow recognition; if it fails, the sweeper picks the alert up (no routing row = not yet decided)."""
    try:
        route_alert(alert_id, org_id)
    except Exception as e:  # noqa: BLE001 - recognition must continue whatever happens here
        log.warning("alert routing failed for alert %s: %s (the sweeper will retry)", alert_id, type(e).__name__)


def route_missing(limit: int = 200) -> int:
    """Safety net: alerts of the last 24 h with no routing row (a crash between storing the alert and routing it) are routed now. Returns how many were decided."""
    now = utcnow()
    with session_factory(system=True) as db:
        pending = db.execute(select(Alert.id, Alert.organization_id).where(Alert.created_at >= now - SWEEP_WINDOW, Alert.created_at <= now - timedelta(seconds=SWEEP_MIN_AGE_S),
                                                                          ~exists().where(AlertRouting.alert_id == Alert.id)).order_by(Alert.id).limit(limit)).all()
    done = 0
    for aid, org in pending:
        try:
            if route_alert(aid, org) is not None:
                done += 1
        except Exception as e:  # noqa: BLE001
            log.warning("alert routing sweep failed for alert %s: %s", aid, type(e).__name__)
    return done


class Sweeper:
    def __init__(self):
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.errors = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            if self._stop.wait(10.0):
                return
            while True:
                try:
                    route_missing()
                except Exception as e:  # noqa: BLE001 - the sweeper must never die
                    self.errors += 1
                    log.warning("alert routing sweeper error: %s", type(e).__name__)
                if self._stop.wait(SWEEP_S):
                    return
        self._thread = threading.Thread(target=loop, daemon=True, name="alert-routing-sweeper")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._thread = None


sweeper = Sweeper()


# ---------------------------------------------------------------- read API (administrators only: it names officers)
def iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def routing_d(db: Session, alert: Alert) -> dict:
    r = db.scalar(select(AlertRouting).where(AlertRouting.alert_id == alert.id))
    if r is None:
        return {"alert_id": alert.id, "recorded": False, "outcome": "not_recorded", "label": LABEL["not_recorded"], "unassigned": False, "mode": mode(), "group": None,
                "reason": "This alert was created before alert routing existed, or routing has not decided it yet. Nothing is assumed.", "planned_count": 0, "deliveries": [],
                "responses": [], "accountability": None}
    g = db.get(CameraGroup, r.group_id) if r.group_id else None
    deliveries = [{"id": x.id, "officer_id": x.officer_id, "officer": x.recipient_label, "role": x.role, "status": x.status, "reason": x.reason, "planned_at": iso(x.created_at),
                   "sent_at": iso(x.sent_at), "delivered_at": iso(x.delivered_at)}
                  for x in db.scalars(select(NotificationOutbox).where(NotificationOutbox.alert_id == alert.id).order_by(NotificationOutbox.id))]
    for d in deliveries:  # name and designation only: the number is never read here
        o = db.get(Officer, d["officer_id"]) if d["officer_id"] else None
        d["designation"] = o.designation if o is not None else ""
    responses = [{"officer_id": x.officer_id, "response": x.response, "note": x.note, "by": x.by_user, "at": iso(x.created_at)}
                 for x in db.scalars(select(AlertResponse).where(AlertResponse.alert_id == alert.id).order_by(AlertResponse.id))]
    return {"alert_id": alert.id, "recorded": True, "outcome": r.outcome, "label": LABEL.get(r.outcome, r.outcome), "unassigned": r.outcome in UNASSIGNED, "mode": r.mode,
            "reason": r.reason, "planned_count": r.planned_count, "decided_at": iso(r.created_at),
            "group": {"id": g.id, "name": g.name, "active": g.active} if g is not None else None, "camera_id": r.camera_id, "deliveries": deliveries, "responses": responses,
            "accountability": {"acknowledged_by_officer_id": r.acknowledged_by_officer_id, "acknowledged_at": iso(r.acknowledged_at), "accepted_by_officer_id": r.accepted_by_officer_id,
                               "accepted_at": iso(r.accepted_at), "action_taken": r.action_taken, "completed_at": iso(r.completed_at), "escalation_level": r.escalation_level,
                               "escalated_at": iso(r.escalated_at)}}


def build_router(require_admin, get_db) -> APIRouter:
    r = APIRouter(tags=["alert-routing"])

    @r.get("/api/alerts/{aid}/routing")
    def alert_routing(aid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        """Who is responsible for this alert, who was planned to be told, and what happened. Names and designations only: never a phone number or evidence."""
        a = db.get(Alert, aid)
        if a is None:
            raise HTTPException(404, "Alert not found.")
        return routing_d(db, a)

    @r.get("/api/alert-routing/unassigned")
    def unassigned(outcome: Optional[str] = None, days: int = 30, limit: int = 100, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        """Alerts nobody is responsible for, for management review (default: the three UNASSIGNED / blocked outcomes). `outcome=disabled` lists those decided while routing was off."""
        want = (outcome,) if outcome else UNASSIGNED
        if any(o not in OUTCOMES for o in want):
            raise HTTPException(422, "outcome must be one of: " + ", ".join(OUTCOMES))
        since = utcnow() - timedelta(days=max(1, min(days, 365)))
        q = (select(AlertRouting, Alert).join(Alert, Alert.id == AlertRouting.alert_id).where(AlertRouting.outcome.in_(want), AlertRouting.created_at >= since)
             .order_by(AlertRouting.id.desc()).limit(max(1, min(limit, 500))))
        items = []
        for rt, al in db.execute(q):
            cam = db.get(Camera, rt.camera_id) if rt.camera_id else None
            g = db.get(CameraGroup, rt.group_id) if rt.group_id else None
            items.append({"alert_id": al.id, "alert_status": al.status, "alert_kind": al.kind, "alert_at": iso(al.created_at), "outcome": rt.outcome, "label": LABEL.get(rt.outcome, rt.outcome),
                          "reason": rt.reason, "camera": {"id": cam.id, "code": cam.code, "name": cam.name} if cam is not None else None,
                          "group": {"id": g.id, "name": g.name, "active": g.active} if g is not None else None})
        counts = {o: n for o, n in db.execute(select(AlertRouting.outcome, func.count()).where(AlertRouting.created_at >= since).group_by(AlertRouting.outcome))}
        return {"mode": mode(), "requested_mode": requested_mode(), "legacy_policy": "legacy_only", "days": days, "counts": {o: counts.get(o, 0) for o in OUTCOMES}, "items": items}

    return r
