"""Incident SMS outbox (Phases 2a and 2b-1). NOTHING IN THIS VERSION CAN SEND A REAL MESSAGE: there is no real provider (smsprovider.py has an empty production
registry), no credential is read, no network connection is opened and no web address is exposed.

Turns health incidents (app/incidents.py) into planned messages to officers, keeps every step in the table notification_outbox, and hands them to a provider. With
INCIDENT_SMS_MODE=off (the default) nothing is planned at all; the planner only runs inside the incident engine, which is itself off by default. Modes are fail-closed (see
smsprovider.py): live_test and live fall back to dry_run unless every requirement is met, and even then real sending waits for the runtime switch, which starts PAUSED.

Who is told (organisation scope; an inactive officer is never told):
  camera disconnected   the officers of the camera's responsible group who have the camera-fault permission
  camera unstable       the IT Team only
  recorder unreachable  the IT Team and the Senior Officer
  unresolved 15 min     the Senior Officer, once, for any incident still open (not for a camera that is part of a recorder outage)
  recovery              only when the incident closes, and only those who were actually told it was down (a dry run counts as told)

One message per incident, kind and officer, ever (unique key): a flapping incident, a restart or a repeated planning pass cannot send twice.
Camera messages on a "suspect" recorder (its last check failed, or two or more of its cameras are down) are held for at most 150 s so that the recorder incident can
cover them; covered cameras get no message of their own (status "suppressed", kept for the record) unless the camera is still down when the outage closes.

Safeguards around real sending (all inactive until a real provider exists):
  the runtime switch (starts paused, persists, the circuit breaker closes it by itself and only an administrator opens it) / recorded SMS consent of the officer /
  single-number live_test (checked when planning, again just before the call, and a third time by a wrapper around the provider) / hard deadline around every provider call,
  after which the message is "unconfirmed" and never re-sent / delivery-status polling with back-off, never claiming "delivered" without the provider's word.

Text: Somali and English in one message, Mogadishu time (UTC+3, shown as EAT); stored times stay UTC. The text never contains a phone number: numbers are read from the
officer record and decrypted only in the instant of sending, and everything a provider says is scrubbed of secrets and numbers before it is stored.
"""
import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, crypto
from . import db as dbm
from . import smsprovider as sp
from . import smshormuud  # noqa: F401  (registers the Hormuud adapter in the production registry; it has no network transport in this version)
from .config import settings
from .db import HealthIncident, NotificationOutbox, NotificationSwitch, NvrDevice, Officer, Organization

log = logging.getLogger("outbox")
log.addFilter(sp.RedactingFilter())  # whatever is logged here never contains a configured secret or a phone number

K_CAMERA, K_UNSTABLE, K_NVR = "camera_disconnected", "camera_unstable", "nvr_unreachable"
DELIVERED = ("sent", "delivered", "dry_run")        # "the officer was told" (in a dry run: would have been told)
FINAL = ("dry_run", "sent", "delivered", "undelivered", "no_receipt", "failed", "cancelled", "rate_limited", "unconfirmed", "suppressed")
USED = ("sending", "sent", "delivered", "undelivered", "no_receipt", "dry_run")   # what counts against the rate limits
EAT = timezone(timedelta(hours=3))                  # Mogadishu: no daylight saving
MAX_LIST = 4                                        # cameras named in one message
PHONE_OK = re.compile(r"^\+[1-9]\d{6,14}$")


def report() -> sp.ConfigReport:
    """The configuration as it is right now, checked offline: what was requested, what is in effect (fail closed), and why they differ."""
    return sp.evaluate(settings)


def mode() -> str:
    return report().effective


def enabled() -> bool:
    return mode() != "off"


# ---------------------------------------------------------------- the provider seam (no real provider yet): see smsprovider.py
Result = sp.SendResult
DryRunProvider = sp.DryRunProvider
provider = DryRunProvider()     # tests replace this with a scripted fake; the production build has no other provider
_DEFAULT_PROVIDER = provider


def switch_paused(db: Session, org: int) -> bool:
    row = db.scalar(select(NotificationSwitch).where(NotificationSwitch.organization_id == org))
    return True if row is None else bool(row.paused)   # no row = paused


def set_switch(db: Session, org: int, paused: bool, actor: str, reason: str) -> None:
    row = db.scalar(select(NotificationSwitch).where(NotificationSwitch.organization_id == org))
    now = _now()
    if row is None:
        row = NotificationSwitch(organization_id=org, paused=paused, reason=reason[:300], changed_by=actor[:64], changed_at=now)
        db.add(row)
    else:
        row.paused, row.reason, row.changed_by, row.changed_at = paused, reason[:300], actor[:64], now
    db.commit()
    audit.log(db, actor, "", "sms sending paused" if paused else "sms sending resumed", None, reason[:300], org_id=org)


# ---------------------------------------------------------------- text
def local_time(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).astimezone(EAT).strftime("%d/%m %H:%M") + " EAT"


def safe(text: Optional[str], n: int = 24) -> str:
    """Names go into an SMS: letters, digits and a few marks only, no control characters or line breaks, short."""
    out = "".join(ch if (ch.isalnum() and ch.isascii()) or ch in " _.-()/" else " " for ch in (text or ""))
    return " ".join(out.split())[:n].strip()


def duration_text(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return f"{s} s"
    m = round(s / 60)
    return f"{m} min" if m < 90 else f"{m // 60}h {m % 60}m"


_EXT = set("^{}\\[~]|")


def count_segments(body: str) -> int:
    """SMS parts this text would cost: GSM-7 (160 / 153 per part, a few marks count double) or, with any other character, UCS-2 (70 / 67)."""
    if all(ord(c) < 128 for c in body):
        units = sum(2 if c in _EXT else 1 for c in body)
        return 1 if units <= 160 else math.ceil(units / 153)
    return 1 if len(body) <= 70 else math.ceil(len(body) / 67)


def render(kind: str, inc_kind: str, ctx: dict) -> str:
    """Somali line, then English line. `ctx`: id, subject, since (datetime), cameras (list of codes), reconnects, minutes, down_s."""
    i, s = ctx["id"], safe(ctx.get("subject"))
    t = local_time(ctx["since"]) if ctx.get("since") else ""
    cams = ctx.get("cameras") or []
    shown = ", ".join(safe(c, 12) for c in cams[:MAX_LIST]) + (f" +{len(cams) - MAX_LIST}" if len(cams) > MAX_LIST else "")
    if kind == "down" and inc_kind == K_CAMERA:
        return f"CCTV #{i}: Kamarada {s} ma shaqaynayo tan iyo {t}. Fadlan hubi.\nCCTV #{i}: Camera {s} is down since {t}. Please check."
    if kind == "down" and inc_kind == K_UNSTABLE:
        n = ctx.get("reconnects", 0)
        return f"CCTV #{i}: Xiriirka kamarada {s} ma degana ({n} dib-u-xirid).\nCCTV #{i}: Camera {s} connection is unstable ({n} reconnects)."
    if kind == "down" and inc_kind == K_NVR:
        n = len(cams)
        return (f"CCTV #{i}: Rikoodhka {s} ma jawaabayo tan iyo {t}. Kamarado saameeyay: {n}" + (f" ({shown})" if n else "") + ".\n"
                f"CCTV #{i}: Recorder {s} is unreachable since {t}. Cameras affected: {n}" + (f" ({shown})" if n else "") + ".")
    if kind == "recovery":
        d = duration_text(ctx.get("down_s", 0))
        extra_so = f" Kamarado: {shown}." if inc_kind == K_NVR and cams else ""
        extra_en = f" Cameras: {shown}." if inc_kind == K_NVR and cams else ""
        return f"CCTV #{i}: Waa hagaagay: {s} caadi ayuu ku soo laabtay (ma shaqayn {d}).{extra_so}\nCCTV #{i}: Recovered: {s} is back to normal (was down {d}).{extra_en}"
    if kind == "escalation":
        m = ctx.get("minutes", 0)
        return f"CCTV #{i}: DIGNIIN: {s} weli lama xalin {m} daqiiqo ka dib.\nCCTV #{i}: ESCALATION: {s} still unresolved after {m} min."
    raise ValueError(f"no text for {kind}/{inc_kind}")


def sample_texts() -> list[dict]:
    """Every message type with sample values, for reviewing the wording (Somali especially) without any incident."""
    since = datetime(2026, 11, 3, 9, 12)
    base = {"id": 12, "subject": "CAM-03 Main gate", "since": since, "cameras": ["CAM-01", "CAM-02", "CAM-03", "CAM-04", "CAM-05"], "reconnects": 3, "minutes": 15, "down_s": 1260}
    rows = [("down", K_CAMERA, "Camera disconnected"), ("down", K_UNSTABLE, "Camera unstable"), ("down", K_NVR, "Recorder unreachable"),
            ("escalation", K_CAMERA, "Escalation after 15 minutes"), ("recovery", K_CAMERA, "Recovery (camera)"), ("recovery", K_NVR, "Recovery (recorder)")]
    out = []
    for kind, ik, label in rows:
        c = dict(base, subject="Main NVR" if ik == K_NVR else base["subject"])
        body = render(kind, ik, c)
        out.append({"label": label, "kind": kind, "incident_kind": ik, "body": body, "segments": count_segments(body), "characters": len(body)})
    return out


# ---------------------------------------------------------------- planning
def _now() -> datetime:
    from . import incidents
    return incidents._now_dt()


class Outbox:
    def __init__(self):
        self.seen: dict[int, tuple[float, float]] = {}   # incident id -> (monotonic first seen, its age in seconds at that moment)
        self.warned: set[tuple[int, str]] = set()
        self.errors = 0
        self.last_plan: Optional[datetime] = None
        self._map: tuple[float, dict[int, int]] = (-1e9, {})
        self._limit_note: dict[int, str] = {}
        self.inflight: set[int] = set()       # rows being sent by this process right now (never "stuck")
        self.failures = 0                     # consecutive provider-side failures
        self.breaker_open = False
        self._prov = None
        self._prov_key = None
        self._guards: dict[int, sp.AllowlistGuard] = {}

    # age of an incident: the wall clock is read once (when first seen); from then on only the monotonic clock moves it, so a system time change cannot trigger a hold
    # release or an escalation early or late. After a restart the stored opening time is read again.
    def age(self, inc: HealthIncident, mono_now: float, wall: datetime) -> float:
        s = self.seen.get(inc.id)
        if s is None:
            first = max(0.0, (wall - inc.opened_at).total_seconds())
            self.seen[inc.id] = (mono_now, first)
            return first
        return s[1] + (mono_now - s[0])

    def recorder_map(self, db: Session, mono_now: float) -> dict[int, int]:
        """camera id -> recorder id (cached for 30 s; recorder_camera_ids reads each recorder's own organisation only)."""
        if mono_now - self._map[0] < 30:
            return self._map[1]
        from . import incidents
        m: dict[int, int] = {}
        for d in db.scalars(select(NvrDevice)):
            for cid in incidents.recorder_camera_ids(db, d):
                m[cid] = d.id
        self._map = (mono_now, m)
        return m

    # -- recipients
    def group_officers(self, db: Session, inc: HealthIncident) -> list[Officer]:
        from . import groups
        if inc.camera_id is None:
            return []
        out = []
        for r in groups.eligible_recipients(db, inc.camera_id, "fault"):
            o = db.get(Officer, r["officer_id"])
            if o is not None and o.active and o.organization_id == inc.organization_id:
                out.append(o)
        return out

    def role_officers(self, db: Session, org: int, senior: bool = False, it: bool = False) -> list[Officer]:
        conds = []
        if senior:
            conds.append(Officer.is_senior.is_(True))
        if it:
            conds.append(Officer.is_it_team.is_(True))
        return list(db.scalars(select(Officer).where(Officer.organization_id == org, Officer.active.is_(True), or_(*conds)).order_by(Officer.id)))

    # -- rows
    def _log(self, db: Session, row: NotificationOutbox, what: str) -> None:
        audit.log(db, "system", "", f"sms outbox #{row.id} {what}"[:200], None, f"{row.kind} for incident #{row.incident_id} to {row.recipient_label} ({row.role}): {row.reason}"[:500],
                  org_id=row.organization_id)

    def is_test_officer(self, officer: Officer) -> bool:
        """Does this officer hold the one approved test number? Compared by the keyed hash (no decryption); rows saved before the hash existed are decrypted in memory."""
        nums = report().test_numbers
        if len(nums) != 1:
            return False
        from . import groups
        if officer.mobile_hash is not None:
            return officer.mobile_hash == groups.mobile_hash(nums[0])
        try:
            return sp.normalize_number(crypto.decrypt_text(officer.mobile_enc)) == nums[0]
        except Exception:  # noqa: BLE001
            return False

    def _add(self, db: Session, inc: HealthIncident, officer: Officer, role: str, kind: str, body: str, status: str, reason: str,
             hold_until: Optional[datetime] = None) -> Optional[NotificationOutbox]:
        if status in ("queued", "held") and mode() == "live_test" and not self.is_test_officer(officer):  # check 1 of 3: only the approved number is ever planned
            status, reason, hold_until = "suppressed", "test mode: not the approved test number", None
        row = NotificationOutbox(organization_id=inc.organization_id, incident_id=inc.id, officer_id=officer.id, recipient_label=officer.full_name[:120], role=role, kind=kind,
                                 dedupe_key=f"{inc.id}:{kind}:{officer.id}", body=body, segments=count_segments(body), status=status, reason=reason[:300], hold_until=hold_until,
                                 provider=provider.name, created_at=_now())
        db.add(row)
        try:
            db.commit()
        except IntegrityError:  # the same message already exists (another pass, a restart): the database allows it once
            db.rollback()
            return None
        self._log(db, row, f"planned as {status}")
        return row

    def _set(self, db: Session, row: NotificationOutbox, status: str, reason: str, **kw) -> None:
        row.status, row.reason, row.updated_at = status, reason[:300], _now()
        for k, v in kw.items():
            setattr(row, k, v)
        db.commit()
        self._log(db, row, status)

    def _ctx(self, db: Session, inc: HealthIncident, wall: datetime) -> dict:
        kids = db.scalars(select(HealthIncident).where(HealthIncident.parent_incident_id == inc.id).order_by(HealthIncident.id)).all() if inc.kind == K_NVR else []
        reconnects = 0
        if inc.kind == K_UNSTABLE:
            tail = inc.summary.split(" - ", 1)[1] if " - " in inc.summary else ""
            reconnects = int(tail.split()[0]) if tail[:1].isdigit() else 0
        return {"id": inc.id, "subject": inc.subject_label, "since": inc.opened_at, "cameras": [k.subject_label.split()[0] for k in kids if k.subject_label],
                "reconnects": reconnects, "down_s": ((inc.closed_at or wall) - inc.opened_at).total_seconds()}

    # -- the planning pass (called by the incident engine, after correlation)
    def plan(self, db: Session, mono_now: float, wall: datetime, recorder_bad: dict) -> None:
        if not enabled():
            return
        self.last_plan = wall
        open_rows = db.scalars(select(HealthIncident).where(HealthIncident.closed_at.is_(None)).order_by(HealthIncident.id)).all()
        by_id = {i.id: i for i in open_rows}
        rec_of = self.recorder_map(db, mono_now)
        down_by_rec: dict[int, int] = {}
        for i in open_rows:
            if i.kind == K_CAMERA and rec_of.get(i.camera_id) is not None:
                down_by_rec[rec_of[i.camera_id]] = down_by_rec.get(rec_of[i.camera_id], 0) + 1
        for inc in open_rows:
            try:
                age = self.age(inc, mono_now, wall)
                parent = by_id.get(inc.parent_incident_id) if inc.parent_incident_id else None
                covered = parent is not None
                if inc.kind == K_NVR:
                    self._root_down(db, inc, wall, it=True, senior=True)
                elif inc.kind == K_UNSTABLE:
                    self._root_down(db, inc, wall, it=True, senior=False)
                elif inc.kind == K_CAMERA:
                    nvr = rec_of.get(inc.camera_id)
                    suspect = nvr is not None and (recorder_bad.get(nvr) is True or down_by_rec.get(nvr, 0) >= 2)
                    self._camera(db, inc, wall, age, covered, parent, suspect)
                if not covered and inc.state == "open" and age >= settings.sms_escalate_after_s:
                    self._escalate(db, inc, wall, age)
            except Exception:  # noqa: BLE001 - one incident's trouble must not stop the others
                db.rollback()
                self.errors += 1
                log.exception("sms planning failed for incident %s", inc.id)
        self._closed(db, wall)
        for k in [k for k in self.seen if k not in by_id]:
            self.seen.pop(k, None)

    def _root_down(self, db, inc, wall, it: bool, senior: bool) -> None:
        body = None
        for o in self.role_officers(db, inc.organization_id, senior=senior, it=it):
            if self._exists(db, inc, "down", o):
                continue
            body = body or render("down", inc.kind, self._ctx(db, inc, wall))
            self._add(db, inc, o, "it" if (it and o.is_it_team) else "senior", "down", body, "queued", "")
        if (inc.id, "down") not in self.warned and not self.role_officers(db, inc.organization_id, senior=senior, it=it):
            self.warned.add((inc.id, "down"))
            audit.log(db, "system", "", f"sms outbox: no recipient for incident #{inc.id}", None, "no active IT Team / Senior Officer is set up for this organisation", org_id=inc.organization_id)

    def _exists(self, db, inc, kind, officer) -> bool:
        return db.scalar(select(NotificationOutbox.id).where(NotificationOutbox.organization_id == inc.organization_id,
                                                              NotificationOutbox.dedupe_key == f"{inc.id}:{kind}:{officer.id}")) is not None

    def _camera(self, db, inc, wall, age, covered, parent, suspect) -> None:
        officers = self.group_officers(db, inc)
        rows = {r.officer_id: r for r in db.scalars(select(NotificationOutbox).where(NotificationOutbox.incident_id == inc.id, NotificationOutbox.kind == "down"))}
        if not officers and not rows:
            if (inc.id, "down") not in self.warned:
                self.warned.add((inc.id, "down"))
                audit.log(db, "system", "", f"sms outbox: no recipient for incident #{inc.id}", None, "no active officer with the fault permission in the camera's group", org_id=inc.organization_id)
            return
        hold = settings.sms_hold_max_s
        body = None
        for o in officers:
            row = rows.get(o.id)
            if row is None:
                body = body or render("down", K_CAMERA, self._ctx(db, inc, wall))
                if covered:
                    self._add(db, inc, o, "group", "down", body, "suppressed", f"covered by recorder outage #{parent.id}")
                elif suspect and age < hold:
                    self._add(db, inc, o, "group", "down", body, "held", "waiting to see whether the recorder is down", hold_until=wall + timedelta(seconds=hold - age))
                else:
                    self._add(db, inc, o, "group", "down", body, "queued", "")
            elif row.status == "held":
                if covered:
                    self._set(db, row, "suppressed", f"covered by recorder outage #{parent.id}")
                elif age >= hold or not suspect:
                    self._set(db, row, "queued", "hold ended" if age >= hold else "the recorder looks fine", hold_until=None)
            elif row.status == "suppressed" and row.reason.startswith("covered") and not covered:
                self._set(db, row, "queued", "the recorder outage ended and this camera is still down")

    def _escalate(self, db, inc, wall, age) -> None:
        body = None
        for o in self.role_officers(db, inc.organization_id, senior=True):
            if self._exists(db, inc, "escalation", o):
                continue
            ctx = dict(self._ctx(db, inc, wall), minutes=int(settings.sms_escalate_after_s // 60))
            body = body or render("escalation", inc.kind, ctx)
            self._add(db, inc, o, "senior", "escalation", body, "queued", f"unresolved for {int(age // 60)} min")

    def _closed(self, db, wall) -> None:
        """Messages for closed incidents: stale ones are cancelled; a recovery goes only to those who were told it was down."""
        for row in db.scalars(select(NotificationOutbox).where(NotificationOutbox.status.in_(("held", "queued")), NotificationOutbox.kind.in_(("down", "escalation")))).all():
            inc = db.get(HealthIncident, row.incident_id) if row.incident_id else None
            if inc is not None and inc.closed_at is not None:
                self._set(db, row, "cancelled", "the incident closed before this was sent")
        for inc in db.scalars(select(HealthIncident).where(HealthIncident.closed_at.is_not(None), HealthIncident.closed_at >= wall - timedelta(hours=24)).order_by(HealthIncident.id)):
            told = db.scalars(select(NotificationOutbox).where(NotificationOutbox.incident_id == inc.id, NotificationOutbox.kind == "down",
                                                               NotificationOutbox.status.in_(DELIVERED))).all()
            body = None
            for t in told:
                o = db.get(Officer, t.officer_id) if t.officer_id else None
                if o is None or self._exists(db, inc, "recovery", o):
                    continue
                body = body or render("recovery", inc.kind, self._ctx(db, inc, wall))
                self._add(db, inc, o, t.role, "recovery", body, "queued", "")

    # ---------------------------------------------------------------- the provider in use
    def active_provider(self):
        """The provider that would be called. An injected one (tests) wins; otherwise dry_run uses the recorder of intentions and live_test / live use the registered provider,
        which in live_test sits behind the destination guard (check 3 of 3). The production registry is empty, so nothing real can ever be returned here."""
        rep = report()
        prov = provider
        if prov is _DEFAULT_PROVIDER:
            if rep.effective not in ("live_test", "live"):
                return _DEFAULT_PROVIDER
            key = (rep.provider, rep.effective, rep.test_numbers)
            if self._prov_key != key:
                first = sp.build(rep.provider, {})
                self._prov, self._prov_key = sp.build(rep.provider, sp.provider_env(rep.provider, first)[0]), key
            prov = self._prov
        if rep.effective == "live_test" and not isinstance(prov, sp.AllowlistGuard):
            guarded = self._guards.get(id(prov))
            if guarded is None or guarded.allowed != {sp.normalize_number(n) for n in rep.test_numbers}:
                guarded = self._guards[id(prov)] = sp.AllowlistGuard(prov, rep.test_numbers)
            prov = guarded
        return prov

    def is_real(self) -> bool:
        """Would a message leave this computer? Only in live_test / live, and only through a provider that is not the dry-run recorder."""
        return mode() in ("live_test", "live") and getattr(self.active_provider(), "name", "dry_run") != "dry_run"

    def _destination_ok(self, number: str, rep: "sp.ConfigReport") -> bool:
        return sp.normalize_number(number) in rep.test_numbers

    def scrub(self, text: Optional[str]) -> str:
        return sp.scrub(text, sp.secret_values())

    def scrub_id(self, text: Optional[str]) -> str:
        """For identifiers and status words the provider assigns: secrets are removed, but a long run of digits and dashes (a message id) is not mistaken for a phone number."""
        return sp.scrub(text, sp.secret_values(), numbers=False)

    def _call(self, fn, timeout: float):
        """Run a provider call under a hard deadline in a throw-away thread. Returns ("ok", value) | ("error", exception) | ("timeout", None). A call that outlives the deadline is
        abandoned: whatever it eventually returns is ignored, and the message is marked unconfirmed, never re-sent."""
        holder: dict = {}

        def run():
            try:
                holder["v"] = fn()
            except BaseException as e:  # noqa: BLE001
                holder["e"] = e
        t = threading.Thread(target=run, daemon=True, name="sms-provider-call")
        t.start()
        t.join(timeout)
        if t.is_alive():
            return "timeout", None
        return ("error", holder["e"]) if "e" in holder else ("ok", holder.get("v"))

    def _timeout(self, prov) -> float:
        return float(getattr(prov, "call_timeout_s", None) or settings.incident_sms_call_timeout_s)

    # -- circuit breaker: consecutive provider-side failures pause sending (persistently); only an administrator resumes
    def _failure(self, db: Session, why: str) -> None:
        self.failures += 1
        if self.failures >= settings.incident_sms_breaker_failures:
            n = self.failures
            self.breaker_open, self.failures = True, 0
            for org in db.scalars(select(Organization.id)).all():
                set_switch(db, org, True, "system", f"automatic pause: {n} provider failures in a row ({why})")
            log.error("incident SMS paused automatically after %d provider failures in a row (%s)", n, why)

    def _success(self) -> None:
        self.failures = 0

    def reset_breaker(self) -> None:
        self.failures, self.breaker_open = 0, False

    # ---------------------------------------------------------------- sending
    def _limited(self, db: Session, row: NotificationOutbox, wall: datetime) -> str:
        when = func.coalesce(NotificationOutbox.sent_at, NotificationOutbox.updated_at)

        def count(since, **eq):
            q = select(func.count()).select_from(NotificationOutbox).where(NotificationOutbox.status.in_(USED), when >= since)
            for k, v in eq.items():
                q = q.where(getattr(NotificationOutbox, k) == v)
            return db.scalar(q) or 0
        hour, day = wall - timedelta(hours=1), wall - timedelta(days=1)
        if count(hour, officer_id=row.officer_id, organization_id=row.organization_id) >= settings.sms_max_per_recipient_hour:
            return "waiting: this officer's hourly limit is reached"
        if count(hour, organization_id=row.organization_id) >= settings.sms_max_per_hour:
            return "waiting: the organisation's hourly limit is reached"
        if count(day, organization_id=row.organization_id) >= settings.sms_max_per_day:
            return "waiting: the organisation's daily limit is reached"
        return ""

    def process(self, limit: int = 50) -> int:
        """Send what is due, check what was accepted, clean up what got stuck. Returns how many messages reached a final state. Safe to call from any thread, any number of times."""
        if not enabled():
            return 0
        wall = _now()
        done = 0
        with dbm.session_factory(system=True) as db:
            try:
                done += self._recover_stuck(db, wall)
            except Exception:  # noqa: BLE001
                db.rollback()
                self.errors += 1
                log.exception("sms stuck-message recovery failed")
            ids = [r for r in db.scalars(select(NotificationOutbox.id).where(NotificationOutbox.status == "queued", or_(NotificationOutbox.next_attempt_at.is_(None),
                                                                                                                         NotificationOutbox.next_attempt_at <= wall)).order_by(NotificationOutbox.id).limit(limit))]
            for rid in ids:
                try:
                    done += self._send_one(db, rid, wall)
                except Exception:  # noqa: BLE001
                    db.rollback()
                    self.errors += 1
                    log.exception("sms sending failed for outbox row %s", rid)
            try:
                done += self.poll(db, wall)
            except Exception:  # noqa: BLE001
                db.rollback()
                self.errors += 1
                log.exception("sms delivery-status check failed")
        return done

    def _send_one(self, db: Session, rid: int, wall: datetime) -> int:
        row = db.get(NotificationOutbox, rid)
        if row is None or row.status != "queued":
            return 0
        officer = db.get(Officer, row.officer_id) if row.officer_id else None
        if officer is None or not officer.active or officer.organization_id != row.organization_id:
            self._set(db, row, "cancelled", "the recipient is not an active officer any more")
            return 1
        inc = db.get(HealthIncident, row.incident_id) if row.incident_id else None
        if row.kind in ("down", "escalation") and inc is not None and inc.closed_at is not None:
            self._set(db, row, "cancelled", "the incident closed before this was sent")
            return 1
        rep = report()
        prov = self.active_provider()
        real = self.is_real()
        if real and rep.org_id and row.organization_id != rep.org_id:
            self._set(db, row, "cancelled", "the SMS credentials belong to another organisation")
            return 1
        limited = self._limited(db, row, wall)
        if limited:
            if (wall - row.created_at).total_seconds() > settings.sms_rate_limit_expiry_s:
                self._set(db, row, "rate_limited", limited.replace("waiting:", "dropped:") + " for too long")
                return 1
            row.next_attempt_at, row.reason, row.updated_at = wall + timedelta(seconds=60), limited, wall
            db.commit()
            if self._limit_note.get(row.id) != limited:  # one audit line per reason, not one per minute
                self._limit_note[row.id] = limited
                self._log(db, row, "deferred")
            return 0
        if real:
            if not officer.sms_consent:  # consent is never assumed
                self._set(db, row, "cancelled", "no recorded SMS consent for this officer")
                return 1
            if switch_paused(db, row.organization_id):  # paused is the default: nothing leaves until an administrator resumes
                row.next_attempt_at, row.reason, row.updated_at = wall + timedelta(seconds=30), "sending is paused; the message waits", wall
                db.commit()
                if self._limit_note.get(row.id) != "paused":
                    self._limit_note[row.id] = "paused"
                    self._log(db, row, "waiting (sending paused)")
                return 0
        try:
            number = crypto.decrypt_text(officer.mobile_enc)
        except Exception:  # noqa: BLE001
            self._set(db, row, "failed", "the stored number could not be read")
            return 1
        try:
            if not PHONE_OK.match(number):
                self._set(db, row, "failed", "the stored number is not a valid international number")
                return 1
            body = row.body
            if real and rep.effective == "live_test":
                if not self._destination_ok(number, rep):  # check 2 of 3: right before the call, from the officer's own number
                    self._set(db, row, "cancelled", "test mode: the destination is not the approved test number")
                    return 1
                since = wall - timedelta(days=1)
                sent_today = db.scalar(select(func.count()).select_from(NotificationOutbox).where(NotificationOutbox.status.in_(USED), NotificationOutbox.provider != "dry_run",
                                                                                                     func.coalesce(NotificationOutbox.sent_at, NotificationOutbox.updated_at) >= since,
                                                                                                     NotificationOutbox.organization_id == row.organization_id)) or 0
                if sent_today >= settings.incident_sms_test_max_per_day:
                    self._set(db, row, "cancelled", "test mode: the daily limit of test messages is reached")
                    return 1
                body = "[TEST] " + body
            claimed = db.execute(update(NotificationOutbox).where(NotificationOutbox.id == rid, NotificationOutbox.status == "queued")
                                 .values(status="sending", attempts=NotificationOutbox.attempts + 1, updated_at=wall, provider=getattr(prov, "name", "?")[:16], next_attempt_at=None)).rowcount
            db.commit()
            if claimed != 1:  # another sender took it
                return 0
            db.refresh(row)
            self.inflight.add(rid)
            try:
                if getattr(prov, "name", "") == "dry_run":
                    kind, val = "ok", prov.send(number, body, row.dedupe_key)
                else:
                    kind, val = self._call(lambda: prov.send(number, body, row.dedupe_key), self._timeout(prov))
            finally:
                self.inflight.discard(rid)
        finally:
            number = None
        if kind == "timeout":
            if real:
                self._failure(db, "no answer in time")
            self._set(db, row, "unconfirmed", f"the provider gave no answer within {int(self._timeout(prov))} s; not re-sent, to avoid a duplicate")
            return 1
        if kind == "error":  # the number and any secret are never part of the record
            label = getattr(val, "delivery_state", "") or type(val).__name__  # POSSIBLY_SENT when the transport says so
            if real:
                self._failure(db, label)
            self._set(db, row, "unconfirmed", f"the provider did not answer clearly ({label}); not re-sent, to avoid a duplicate")
            return 1
        res = val
        extra = dict(provider_status=self.scrub_id(getattr(res, "provider_status", ""))[:40], provider_error_code=self.scrub_id(getattr(res, "error_code", ""))[:40],
                     billed_segments=int(getattr(res, "segments_billed", 0) or 0))
        detail = self.scrub(res.detail)
        if getattr(res, "delivery_state", ""):
            detail = f"[{res.delivery_state}] {detail}"  # what is known about whether the message reached the provider, in the record
        if res.status in ("dry_run", "sent"):
            if real:
                self._success()
            caps = getattr(prov, "capabilities", sp.Capabilities())
            nxt = _now() + timedelta(seconds=settings.incident_sms_status_delays_s[0]) if (res.status == "sent" and caps.supports_status_poll and res.provider_id) else None
            self._set(db, row, res.status, detail or ("dry run: nothing was sent" if res.status == "dry_run" else "accepted by the provider"),
                      sent_at=_now(), provider_message_id=self.scrub_id(res.provider_id or "")[:80], next_status_check_at=nxt, **extra)
            return 1
        if res.status == "retry":
            if real:
                self._failure(db, "temporary failure")
            if row.attempts >= settings.sms_max_attempts:
                self._set(db, row, "failed", f"gave up after {row.attempts} attempts: {detail}", **extra)
                return 1
            delays = settings.sms_retry_delays_s
            wait = max(delays[min(row.attempts - 1, len(delays) - 1)], float(getattr(res, "retry_after_s", 0) or 0))
            self._set(db, row, "queued", f"attempt {row.attempts} failed ({detail}); trying again", next_attempt_at=_now() + timedelta(seconds=wait), **extra)
            return 0
        if res.status == "rejected":
            if real and getattr(res, "provider_level", False):  # credentials, balance, sender ID: the next message will fail the same way, so this counts toward the breaker
                self._failure(db, "account-level refusal")
            self._set(db, row, "failed", f"the provider refused it: {detail}", **extra)
            return 1
        if real:
            self._failure(db, "unclear answer")
        self._set(db, row, "unconfirmed", "the provider's answer was not understood; not re-sent, to avoid a duplicate", **extra)
        return 1

    # ---------------------------------------------------------------- delivery status (polling)
    def poll(self, db: Session, wall: datetime) -> int:
        """Ask the provider where accepted messages are. Only the provider's word moves a message to delivered or undelivered; no answer in time is "no receipt", never "delivered"."""
        prov = self.active_provider()
        if not getattr(prov, "capabilities", sp.Capabilities()).supports_status_poll:
            return 0
        done = 0
        rows = db.scalars(select(NotificationOutbox).where(NotificationOutbox.status == "sent", NotificationOutbox.next_status_check_at.is_not(None),
                                                           NotificationOutbox.next_status_check_at <= wall).order_by(NotificationOutbox.id).limit(50)).all()
        delays = settings.incident_sms_status_delays_s
        for r in rows:
            if r.sent_at is not None and (wall - r.sent_at).total_seconds() > settings.incident_sms_receipt_timeout_s:
                self._set(db, r, "no_receipt", "no delivery report arrived in time: the message was accepted, but whether it was delivered is unknown", next_status_check_at=None)
                done += 1
                continue
            kind, val = self._call(lambda: prov.fetch_status(r.provider_message_id), self._timeout(prov))
            r.status_checks += 1
            state = getattr(val, "state", "unknown") if kind == "ok" else "unknown"
            pstat = self.scrub_id(getattr(val, "provider_status", ""))[:40] if kind == "ok" else ""
            if state == "delivered":
                self._set(db, r, "delivered", "the provider reports it delivered", delivered_at=_now(), next_status_check_at=None, provider_status=pstat)
                done += 1
            elif state == "undelivered":
                self._set(db, r, "undelivered", self.scrub(getattr(val, "detail", "")) or "the provider reports it was not delivered", next_status_check_at=None, provider_status=pstat,
                          provider_error_code=self.scrub_id(getattr(val, "error_code", ""))[:40])
                done += 1
            else:  # pending, unknown, an error or a timeout: ask again later, with growing waits
                r.next_status_check_at = _now() + timedelta(seconds=delays[min(r.status_checks, len(delays) - 1)])  # the first wait (delays[0]) was set when it was accepted
                if pstat:
                    r.provider_status = pstat
                r.updated_at = _now()
                db.commit()
        return done

    def _recover_stuck(self, db: Session, wall: datetime) -> int:
        """A message left 'sending' (and not being sent right now by this process) can never be confirmed: say so, never re-send. Runs on every pass, not only at start."""
        cutoff = wall - timedelta(seconds=max(settings.sms_unconfirmed_after_s, 3 * settings.incident_sms_call_timeout_s))
        n = 0
        for r in db.scalars(select(NotificationOutbox).where(NotificationOutbox.status == "sending", NotificationOutbox.updated_at < cutoff)).all():
            if r.id not in self.inflight:
                self._set(db, r, "unconfirmed", "interrupted before delivery was confirmed; not re-sent")
                n += 1
        return n

    def recover_interrupted(self) -> int:
        """At start: rows left 'sending' by a process that died cannot be confirmed."""
        cutoff = _now() - timedelta(seconds=settings.sms_unconfirmed_after_s)
        with dbm.session_factory(system=True) as db:
            rows = db.scalars(select(NotificationOutbox).where(NotificationOutbox.status == "sending", NotificationOutbox.updated_at < cutoff)).all()
            for r in rows:
                self._set(db, r, "unconfirmed", "interrupted before delivery was confirmed; not re-sent")
            return len(rows)


box = Outbox()


class Sender:
    """The background thread that calls box.process(). Started only when INCIDENT_SMS_MODE is not off."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        rep = report()
        if rep.requested != "off":
            log.info("incident SMS: requested mode %s, effective mode %s%s", rep.requested, rep.effective, f" ({'; '.join(rep.problems)})" if rep.problems else "")
            if rep.requested != rep.effective:
                log.warning("incident SMS: %s was requested but is NOT in effect; running as %s. Nothing real can be sent.", rep.requested, rep.effective)
        if not enabled() or (self._thread and self._thread.is_alive()):
            return
        box.recover_interrupted()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="sms-outbox")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.wait(settings.sms_poll_s):
            try:
                box.process()
            except Exception:  # noqa: BLE001
                box.errors += 1
                log.exception("sms outbox pass failed")


sender = Sender()


# ---------------------------------------------------------------- API (administrators only: it names officers and incidents)
def row_d(r: NotificationOutbox) -> dict:
    from . import health
    iso = lambda dt: health.iso(health._ts(dt)) if dt else None  # noqa: E731
    return {"id": r.id, "incident_id": r.incident_id, "officer_id": r.officer_id, "recipient": r.recipient_label, "role": r.role, "kind": r.kind, "status": r.status,
            "reason": r.reason, "attempts": r.attempts, "segments": r.segments, "body": r.body, "provider": r.provider, "created_at": iso(r.created_at),
            "updated_at": iso(r.updated_at), "sent_at": iso(r.sent_at), "hold_until": iso(r.hold_until), "next_attempt_at": iso(r.next_attempt_at),
            "provider_status": r.provider_status, "provider_error_code": r.provider_error_code, "billed_segments": r.billed_segments, "status_checks": r.status_checks,
            "next_status_check_at": iso(r.next_status_check_at), "delivered_at": iso(r.delivered_at),
            "real_message_sent": r.status in ("sent", "delivered", "undelivered", "no_receipt") and r.provider != "dry_run"}


class SwitchIn(BaseModel):
    paused: bool
    reason: str = Field("", max_length=300)
    confirm: str = Field("", max_length=20)


def build_router(require_admin, get_db) -> APIRouter:
    r = APIRouter(tags=["notification-outbox"])

    @r.get("/api/notification-outbox/status")
    def status(db: Session = Depends(get_db), _: str = Depends(require_admin)):
        counts = {}
        for st, n in db.execute(select(NotificationOutbox.status, func.count()).where(NotificationOutbox.alert_id.is_(None)).group_by(NotificationOutbox.status)):  # incident messages; alert deliveries are in /api/alerts/{id}/routing
            counts[st] = n
        wall = _now()
        when = func.coalesce(NotificationOutbox.sent_at, NotificationOutbox.updated_at)
        hour = db.scalar(select(func.count()).select_from(NotificationOutbox).where(NotificationOutbox.status.in_(USED), when >= wall - timedelta(hours=1))) or 0
        day = db.scalar(select(func.count()).select_from(NotificationOutbox).where(NotificationOutbox.status.in_(USED), when >= wall - timedelta(days=1))) or 0
        rep = report()
        org = db.info.get("org_id")
        paused = switch_paused(db, org) if org else True
        officers = db.scalars(select(Officer).where(Officer.active.is_(True))).all()
        real = box.is_real()
        return {"mode": rep.effective, "requested_mode": rep.requested, "problems": rep.problems, "unverified": rep.unverified, "credentials": rep.credentials, "enabled": rep.effective != "off", "provider": getattr(box.active_provider(), "name", "dry_run"),
                "sends_real_messages": bool(real and not paused), "can_send_real": rep.can_send_real, "paused": paused, "test_number": rep.test_number,
                "breaker_open": box.breaker_open, "consent": {"granted": sum(1 for o in officers if o.sms_consent), "active_officers": len(officers)},
                "by_status": counts, "total": sum(counts.values()), "last_hour": hour, "last_day": day, "errors": box.errors,
                "limits": {"per_recipient_hour": settings.sms_max_per_recipient_hour, "per_hour": settings.sms_max_per_hour, "per_day": settings.sms_max_per_day},
                "rules": {"hold_max_s": settings.sms_hold_max_s, "escalate_after_s": settings.sms_escalate_after_s, "max_attempts": settings.sms_max_attempts}}

    @r.get("/api/notification-outbox/config-check")
    def config_check(_: str = Depends(require_admin)):
        """The configuration checked offline: what is requested, what is in effect, what is missing. Variable names only, never a value."""
        return report().public()

    @r.get("/api/notification-outbox/switch")
    def switch(db: Session = Depends(get_db), _: str = Depends(require_admin)):
        org = db.info.get("org_id")
        row = db.scalar(select(NotificationSwitch).where(NotificationSwitch.organization_id == org))
        from . import health
        return {"paused": True if row is None else bool(row.paused), "default_paused": row is None, "reason": row.reason if row else "", "changed_by": row.changed_by if row else None,
                "changed_at": health.iso(health._ts(row.changed_at)) if row and row.changed_at else None, "breaker_open": box.breaker_open}

    @r.post("/api/notification-outbox/switch")
    def set_the_switch(body: SwitchIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        """Pause (always allowed) or resume (needs the typed word RESUME and a reason) real sending. Dry runs are not affected by the switch."""
        org = db.info.get("org_id")
        if not body.paused:
            if body.confirm != "RESUME":
                raise HTTPException(422, 'To resume sending type RESUME in the confirmation field.')
            if not body.reason.strip():
                raise HTTPException(422, "Give a reason for resuming.")
            box.reset_breaker()
        set_switch(db, org, body.paused, actor, body.reason.strip() or ("paused by an administrator" if body.paused else ""))
        return switch(db, actor)

    @r.get("/api/notification-outbox/preview")
    def preview(_: str = Depends(require_admin)):
        return sample_texts()

    @r.get("/api/notification-outbox")
    def list_rows(status: Optional[str] = None, incident_id: Optional[int] = None, limit: int = 100, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        q = select(NotificationOutbox).order_by(NotificationOutbox.id.desc()).limit(max(1, min(limit, 500)))
        q = q.where(NotificationOutbox.alert_id.is_(None))  # the incident SMS list; recognition-alert deliveries are shown by /api/alerts/{id}/routing
        if status:
            q = q.where(NotificationOutbox.status == status)
        if incident_id is not None:
            q = q.where(NotificationOutbox.incident_id == incident_id)
        return [row_d(x) for x in db.scalars(q)]

    @r.get("/api/notification-outbox/{rid}")
    def one(rid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        x = db.get(NotificationOutbox, rid)
        if x is None:
            raise HTTPException(404, "Message not found.")
        from .db import AuditLog
        hist = db.scalars(select(AuditLog).where(AuditLog.action.like(f"sms outbox #{rid} %")).order_by(AuditLog.id)).all()
        from . import health
        return {**row_d(x), "history": [{"ts": health.iso(health._ts(a.ts)), "action": a.action, "detail": a.detail} for a in hist]}

    return r
