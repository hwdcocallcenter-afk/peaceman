"""FastAPI application: auth, students, cameras, recognition, alerts, dashboard, AI summaries."""
import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator, Literal, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from . import audit, auth, camerasetup, crypto, eventcenter, face, groups, health, hub, investigations, live, llm, messages, notify, nvr, playback, playback_stream, recording_scan, recorder_monitor, alert_router, incidents, outbox, serverlock, service, simulated, sysmon, videojobs
from . import db as dbm
from .config import ROOT, settings
from .db import Alert, Branch, Camera, Event, FaceTemplate, ReferencePhoto, Student, WatchRule, utcnow
from .tenancy import CrossTenantError

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("app")
def max_upload_bytes() -> int:
    return settings.max_upload_mb * 1024 * 1024  # MAX_UPLOAD_MB, default 20
DIST = ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        serverlock.guard_startup()  # one server at a time on the shared database; refuses to start otherwise (before anything is opened)
    except serverlock.ServerLockError as e:
        logging.getLogger("app").critical("THE SERVER WAS NOT STARTED: %s", e)
        raise
    dbm.init_engine()
    org = dbm.ensure_default_org()
    with dbm.session_factory(org_id=org) as s:
        dbm.seed(s)
    auth.sync_env_accounts()
    notify.recover_interrupted()
    notify.start_background()  # logs whether alert emails can be sent; sends recent missed ones
    auth.cleanup()
    videojobs.manager.start()  # recorded-video analysis: one job at a time, in a separate process
    with dbm.session_factory(system=True) as s:  # after a restart no browser is sending frames: a leftover "online" flag is stale
        n = s.execute(update(Camera).where(Camera.source_type == "webcam", Camera.status == "online").values(status="offline")).rowcount
        s.commit()
        if n:
            log.info("Reset %d browser webcam(s) to offline: nothing is sending frames after a restart. Press Start webcam to reconnect.", n)
    with dbm.session_factory(system=True) as s:  # maintenance across all organizations
        if (m := service.apply_default_districts(s)):
            audit.log(s, "system", "", "camera district labels initialised from configured defaults", None, f"cameras={m}")
        n = service.purge_old_events(s)
        if n:
            log.info("Retention: purged %d old events", n)
        if (m := service.migrate_templates(s)):
            log.info("Encrypted %d legacy plaintext face templates", m)
        if (m := service.purge_expired_registry(s)):
            log.info("Registry: removed biometrics of %d long-expired records", m)
    if not settings.admin_password:
        log.warning("ADMIN_PASSWORD is not set - admin login is disabled. Copy .env.example to .env.")
    eng = face.get_engine()
    log.info("Face engine available=%s %s", eng.available, eng.error)
    if (ts := camerasetup.rtsp_transport_state())["note"]:
        log.warning(ts["note"])
    live.manager.sync()
    live.manager.start_supervisor()  # replaces a dead or stuck camera worker
    recording_scan.scanner.start()  # reads what recorders hold (only those switched on; metadata only)
    incidents.engine.start()  # camera health incidents: observe-only, sends nothing
    recorder_monitor.monitor.start()  # live recorder reachability: TCP probe only, no login, never writes to the database
    alert_router.sweeper.start()  # routes any alert that has no responsibility record yet (dry run / off only; sends nothing)
    outbox.sender.start()  # incident SMS outbox: DRY RUN only, and only when SMS_INCIDENTS_MODE=dry_run (default off)
    yield
    videojobs.manager.stop()
    serverlock.lock.release()
    notify.stop_background()
    live.manager.stop_all()
    playback_stream.manager.close_all()
    recording_scan.scanner.stop()
    outbox.sender.stop()
    incidents.engine.stop()
    recorder_monitor.monitor.stop()
    alert_router.sweeper.stop()
    health.flush_all()


app = FastAPI(title="Smart CCTV Camera Demo", lifespan=lifespan)


@app.exception_handler(CrossTenantError)
async def _cross_tenant(request: Request, exc: CrossTenantError):
    """Reaching for another organization's data looks exactly like asking for something that does not exist."""
    return JSONResponse({"detail": "Not found."}, status_code=404)

AUDIT_SKIP = ("/api/recognize", "/api/auth/", "/api/audit")  # high-volume or logged explicitly
AUDIT_GET = ("/photos/", "/evidence")  # reads of sensitive images are audited


@app.middleware("http")
async def audit_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/") and not path.startswith(AUDIT_SKIP) and (
            request.method in ("POST", "PUT", "PATCH", "DELETE") or (request.method == "GET" and any(k in path for k in AUDIT_GET) and not path.endswith("/thumb"))):  # thumbnails: the archive search is audited instead
        who = _principal(request)
        with dbm.session_factory(org_id=who.org_id if who else None, system=not who) as s:  # no session: platform-level entry
            audit.log(s, who.username if who else "anonymous", who.role if who else "", f"{request.method} {path}", response.status_code)
    return response


# ---------------------------------------------------------------- auth
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
_NONE = object()


def _principal(request: Request) -> Optional[auth.Principal]:
    """The signed-in user for this request (server-side session lookup), resolved once per request."""
    p = getattr(request.state, "_principal", _NONE)
    if p is _NONE:
        p = request.state._principal = auth.resolve_session(request.cookies.get("session"))
    return p


def get_db(request: Request) -> Iterator[Session]:
    """Request-scoped session bound to the caller's organization. Without a valid session the session is unbound and
    refuses tenant tables (the route's own auth dependency answers 401 first)."""
    p = _principal(request)
    with dbm.session_factory(org_id=p.org_id if p else None) as s:
        yield s


def require_user(request: Request) -> str:
    """Any signed-in account (admin or reviewer). State-changing calls also need the CSRF header."""
    p = _principal(request)
    if not p:
        raise HTTPException(401, "Login required.")
    if request.method not in SAFE_METHODS and not auth.csrf_ok(p, request.headers.get("x-csrf-token")):
        raise HTTPException(403, "CSRF token missing or invalid.")
    request.state.role, request.state.org = p.role, p.org_id
    return p.username


def require_admin(request: Request) -> str:
    """Administrator only: registry, biometrics, cameras, rules, data controls."""
    user = require_user(request)
    if request.state.role != "admin":
        raise HTTPException(403, "Administrator role required.")
    return user


app.include_router(investigations.build_router(require_user, require_admin, get_db))
app.include_router(groups.build_router(require_admin, get_db))
app.include_router(incidents.build_router(require_user, get_db))
app.include_router(outbox.build_router(require_admin, get_db))
app.include_router(alert_router.build_router(require_admin, get_db))


class Login(BaseModel):
    username: str = Field(max_length=254)
    password: str = Field(max_length=1024)


class MfaLogin(BaseModel):
    challenge: str = Field(max_length=200)
    code: str = Field(max_length=12)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _start_session(response: Response, token: str) -> None:
    age = int(settings.session_hours * 3600)
    response.set_cookie("session", token, httponly=True, samesite="strict", secure=settings.cookie_secure, max_age=age)
    response.set_cookie("csrf", auth.csrf_for(token), httponly=False, samesite="strict", secure=settings.cookie_secure,
                        max_age=age)  # readable by the page so it can echo it in X-CSRF-Token


def _auth_call(fn, *args):
    try:
        return fn(*args)
    except auth.AuthError as e:
        raise HTTPException(e.status, e.message)


@app.post("/api/auth/login")
def login(body: Login, request: Request, response: Response):
    kind, token, who = _auth_call(auth.login, body.username, body.password, _ip(request))
    if kind == "mfa":
        return {"mfa_required": True, "challenge": token}
    _start_session(response, token)
    return {"username": who.username, "role": who.role}


@app.post("/api/auth/login/mfa")
def login_mfa(body: MfaLogin, request: Request, response: Response):
    token, who = _auth_call(auth.complete_mfa, body.challenge, body.code, _ip(request))
    _start_session(response, token)
    return {"username": who.username, "role": who.role}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    """Revokes the server-side session. Not CSRF-protected on purpose: a forced logout is harmless (SameSite=Strict too)."""
    auth.revoke_session(request.cookies.get("session"))
    response.delete_cookie("session")
    response.delete_cookie("csrf")
    return {"ok": True}


@app.post("/api/auth/logout-all")
def logout_all(request: Request, response: Response, _: str = Depends(require_user)):
    auth.revoke_user_sessions(_principal(request).user_id)
    response.delete_cookie("session")
    response.delete_cookie("csrf")
    return {"ok": True}


@app.get("/api/auth/me")
def me(request: Request, user: str = Depends(require_user)):
    return {"username": user, "role": request.state.role}


class MfaCode(BaseModel):
    code: str = Field(max_length=12)


class MfaDisable(BaseModel):
    password: str = Field(max_length=1024)
    code: str = Field(max_length=12)


@app.post("/api/auth/mfa/setup")
def mfa_setup(request: Request, _: str = Depends(require_user)):
    """Returns the new TOTP secret once, for the signed-in user to add to an authenticator app. Not active until confirmed."""
    secret, uri = _auth_call(auth.mfa_begin, _principal(request).user_id)
    return {"secret": secret, "otpauth_uri": uri}


@app.post("/api/auth/mfa/enable")
def mfa_enable(body: MfaCode, request: Request, user: str = Depends(require_user)):
    _auth_call(auth.mfa_enable, _principal(request).user_id, body.code)
    _audit_auth(request, user, "mfa enabled")
    return {"mfa_enabled": True}


@app.post("/api/auth/mfa/disable")
def mfa_disable(body: MfaDisable, request: Request, user: str = Depends(require_user)):
    _auth_call(auth.mfa_disable, _principal(request).user_id, body.password, body.code, request.cookies.get("session"))
    _audit_auth(request, user, "mfa disabled")
    return {"mfa_enabled": False}


def _audit_auth(request: Request, user: str, action: str) -> None:
    with dbm.session_factory(org_id=request.state.org) as s:
        audit.log(s, user, request.state.role, action, 200)


@app.get("/api/config")
def public_config(_: str = Depends(require_user)):
    eng = face.get_engine()
    return {"demo_mode": True, "similarity_threshold": settings.similarity_threshold,
            "cooldown_seconds": settings.cooldown_seconds, "retention_days": settings.retention_days,
            "ai_configured": settings.ai_configured, "face_engine_available": eng.available,
            "face_engine_error": eng.error, "process_fps": settings.process_fps,
            "evidence_enabled": settings.evidence_enabled, "liveness_detection": False,
            "timezone": display_timezone(), "display_language": settings.display_language, "evidence_unknown_faces": settings.evidence_unknown_faces, "encryption_at_rest": True, "sms_configured": notify.sms_configured(),
            "unknown_face_alerts": settings.unknown_face_alerts,
            "max_upload_mb": settings.max_upload_mb, "max_image_megapixels": settings.max_image_megapixels}


# ---------------------------------------------------------------- helpers
def display_timezone() -> str:
    return messages.tz_name()


def _count_by(rows: list[dict], key: str) -> dict:
    out: dict = {}
    for r in rows:
        out[r[key]] = out.get(r[key], 0) + 1
    return out


def branch_d(b: Branch) -> dict:
    return {"id": b.id, "name": b.name, "city": b.city, "active": b.active}


def student_d(s: Student) -> dict:
    return {"id": s.id, "student_code": s.student_code, "full_name": s.full_name, "status": s.status,
            "branch": {"id": s.branch.id, "name": s.branch.name}, "templates": len(s.templates),
            "registration": ("Enrolled" if s.templates else "Photo stored - not ready for recognition" if s.photos else "Not enrolled") if s.status == "active" else "Deactivated",
            "enrollment_status": "enrolled" if s.templates else "stored_pending_review" if s.photos else "not_enrolled",
            "created_at": service.iso(s.created_at),
            "monitoring_reason": s.monitoring_reason, "authorization_ref": s.authorization_ref,
            "review_status": s.review_status, "valid_from": _day(s.valid_from), "expires_at": _day(s.expires_at),
            "applicable_branch_ids": sorted(service.csv_ids(s.applicable_branch_ids)),
            "consent_status": s.consent_status, "consent_recorded_at": service.iso(s.consent_recorded_at),
            "consent_recorded_by": s.consent_recorded_by, "registered_district": s.registered_district,
            "monitoring": service.monitoring_state(s), "photo_ids": [p.id for p in s.photos],
            "rules": [rule_d(r) for r in s.rules]}


def _day(d: Optional[datetime]) -> Optional[str]:
    return d.strftime("%Y-%m-%d") if d else None


def rule_d(r: WatchRule) -> dict:
    return {"id": r.id, "student_id": r.student_id, "name": r.name, "kind": r.kind, "branch_id": r.branch_id,
            "camera_id": r.camera_id, "exempt_branch_ids": sorted(service.csv_ids(r.exempt_branch_ids)),
            "priority": r.priority, "enabled": r.enabled, "starts_at": _day(r.starts_at), "expires_at": _day(r.expires_at)}


CAMERA_LABELS = {
    "simulated": ("VIDEO DEMO - simulated footage (not a real CCTV feed)", False),
    "video_file": ("VIDEO DEMO - prerecorded file", False),
    "ip": ("LIVE - IP camera", True),
    "local_device": ("LIVE - local USB webcam (read by this computer)", True),
    "webcam": ("LIVE - browser webcam", True),
    "none": ("UNCONFIGURED - no camera source", False),
}
UNCONFIGURED_MSG = "No camera source is configured for this channel. Nothing is being monitored."
DISCONNECTED_MSG = {"ip": "The IP camera is not reachable; reconnection is retried automatically.",
                    "local_device": "The USB camera is not delivering frames (unplugged, in use by another program or unsupported); reconnection is retried automatically.",
                    "webcam": "The browser webcam is not running. Start it on the Cameras page."}


def source_state(c: Camera, delivering: Optional[bool] = None) -> tuple[str, str]:
    """LIVE (a real source is delivering), DISCONNECTED (a real source is configured but not delivering),
    UNCONFIGURED (no real source) or VIDEO DEMO (simulated / prerecorded). Generated footage is never LIVE."""
    t = c.source_type
    if t in ("simulated", "video_file"):
        return "VIDEO DEMO", "Simulated or prerecorded footage. This is not a real CCTV feed."
    if t == "none" or (t in ("ip", "local_device") and not c.source_url_enc):
        return "UNCONFIGURED", UNCONFIGURED_MSG
    if c.status == "offline":
        return "DISCONNECTED", DISCONNECTED_MSG.get(t, "The camera is not connected.")
    if t in ("ip", "local_device") and delivering is False:
        return "DISCONNECTED", ("Connected, but no fresh picture has arrived recently. It is shown as LIVE again as soon as the camera delivers new "
                                "frames; the connection is retried automatically.")
    if t == "webcam" and delivering is False:
        return "DISCONNECTED", ("The browser webcam is switched on but no frames are reaching the server (Automatic recognition is off, "
                                "the page was closed, or the camera stopped). Press Start webcam again and keep this page open.")
    return "LIVE", ""


def _source_host(c: Camera) -> Optional[str]:
    if not c.source_url_enc:
        return None
    url = crypto.decrypt_text(c.source_url_enc)
    if c.source_type == "local_device":
        return f"USB device {url}"
    return camerasetup.public_host(c.source_type, url)


def _alert_status(db: Session, e: Event) -> Optional[str]:
    a = db.scalars(select(Alert).where(Alert.event_id == e.id)).first()
    return a.status if a else None


def camera_d(c: Camera, db: Session) -> dict:
    # seeded sample rows have invented times: they are never shown as a camera's latest detection
    last = db.scalars(select(Event).where(Event.camera_id == c.id, Event.input_source != "sample").order_by(Event.ts.desc())).first()
    label, is_live = CAMERA_LABELS[c.source_type]
    delivering = None
    if c.status == "online":
        delivering = health.webcam_delivering(c) if c.source_type == "webcam" else (health.server_delivering(c) if c.source_type in ("ip", "local_device") else None)
    state, state_msg = source_state(c, delivering)
    return {**health.brief(c), "source_state": state, "source_message": state_msg, "id": c.id, "code": c.code, "name": c.name, "source_type": c.source_type, "status": c.status,
            "branch": {"id": c.branch.id, "name": c.branch.name}, "district": c.district, "label": label, "is_live": is_live,
            "district_verified": service.district_verified(c), "district_verified_by": c.district_verified_by if service.district_verified(c) else None,
            "district_verified_at": service.iso(c.district_verified_at) if service.district_verified(c) else None,
            # OFFLINE, LIVE (real camera feed) or VIDEO DEMO (simulated / prerecorded: never shown as live)
            "display_status": "OFFLINE" if c.status == "offline" or state in ("DISCONNECTED", "UNCONFIGURED") else ("LIVE" if is_live else "VIDEO DEMO"),
            "source_host": _source_host(c), "monitoring": live.manager.running(c.id),
            "last_event": service.event_dict(last, _alert_status(db, last)) if last else None}


def parse_day(s: Optional[str], end: bool = False) -> Optional[datetime]:
    if not s:
        return None
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "Dates must be YYYY-MM-DD.")
    return d + timedelta(days=1) if end else d


def filtered_events(branch_id, date_from, date_to):
    q = select(Event)
    if branch_id:
        q = q.where(Event.observed_branch_id == branch_id)
    if (d := parse_day(date_from)):
        q = q.where(Event.ts >= d)
    if (d := parse_day(date_to, True)):
        q = q.where(Event.ts < d)
    return q


async def read_upload(f: UploadFile) -> bytes:
    limit = max_upload_bytes()
    data = await f.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"Image file is larger than the {settings.max_upload_mb} MB limit; resize or compress it and try again.")
    return data


# ---------------------------------------------------------------- branches / students
@app.get("/api/branches")
def branches(db: Session = Depends(get_db), _: str = Depends(require_user)):
    return [branch_d(b) for b in db.scalars(select(Branch).order_by(Branch.id))]


def _parse_day(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(422, "Dates must be YYYY-MM-DD.")


class StudentIn(BaseModel):
    student_code: str = Field(min_length=2, max_length=32)
    full_name: str = Field(min_length=1, max_length=120)
    branch_id: int
    monitoring_reason: str = Field("", max_length=1000)
    authorization_ref: str = Field("", max_length=120)
    review_status: Literal["pending", "approved", "rejected"] = "approved"
    valid_from: Optional[str] = None
    expires_at: Optional[str] = None
    applicable_branch_ids: list[int] = []
    consent_status: Literal["unrecorded", "granted", "withdrawn"] = "unrecorded"
    registered_district: Optional[str] = Field(None, max_length=80)  # optional label; never inferred


def _apply_registry(s: Student, body: StudentIn, db: Session, actor: str) -> None:
    fields = body.model_fields_set
    if "consent_status" in fields and body.consent_status != s.consent_status:
        old, detail = s.consent_status, ""
        s.consent_status = body.consent_status
        s.consent_recorded_at, s.consent_recorded_by = utcnow(), actor
        if body.consent_status == "withdrawn":  # consent withdrawn => matching stops and biometric data is erased
            frames = service.delete_person_evidence(db, s)
            detail = f", erased templates={len(s.templates)} photos={len(s.photos)} evidence_frames={frames}"
            service.delete_biometrics(db, s)
            detail += f", sightings={service.delete_person_sightings(db, s)}"  # location history of a person who withdrew consent
        db.commit()  # secure_delete is on: freed pages are overwritten
        audit.log(db, actor, "admin", f"consent change person {s.id}", 200, f"{old}->{body.consent_status}{detail}")
    if any(b not in {x.id for x in db.scalars(select(Branch))} for b in body.applicable_branch_ids):
        raise HTTPException(400, "Unknown branch in applicable sites.")
    for f in ("monitoring_reason", "authorization_ref", "review_status"):
        if f in fields:
            setattr(s, f, getattr(body, f))
    if "registered_district" in fields:
        s.registered_district = " ".join((body.registered_district or "").split()) or None
    for f in ("valid_from", "expires_at"):
        if f in fields:
            old, new = getattr(s, f), _parse_day(getattr(body, f))
            setattr(s, f, new)
            if s.id is not None and old != new:  # the authorisation period is never changed silently
                audit.log(db, actor, "admin", f"authorization period change person {s.id}", 200, f"{f} {_day(old) or 'open'} -> {_day(new) or 'open'}")
    if "applicable_branch_ids" in fields:
        s.applicable_branch_ids = ",".join(str(i) for i in sorted(set(body.applicable_branch_ids)))


@app.get("/api/students")
def list_students(db: Session = Depends(get_db), _: str = Depends(require_user)):
    return [student_d(s) for s in db.scalars(select(Student).order_by(Student.student_code))]


@app.post("/api/students", status_code=201)
def create_student(body: StudentIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    if not db.get(Branch, body.branch_id):
        raise HTTPException(400, "Unknown branch.")
    if db.scalars(select(Student).where(Student.student_code == body.student_code)).first():
        raise HTTPException(409, "Student ID already exists.")
    s = Student(student_code=body.student_code, full_name=body.full_name, branch_id=body.branch_id)
    _apply_registry(s, body, db, actor)
    db.add(s)
    db.commit()
    return student_d(s)


def _student(db, sid) -> Student:
    s = db.get(Student, sid)
    if not s:
        raise HTTPException(404, "Student not found.")
    return s


@app.put("/api/students/{sid}")
def update_student(sid: int, body: StudentIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    s = _student(db, sid)
    if not db.get(Branch, body.branch_id):
        raise HTTPException(400, "Unknown branch.")
    clash = db.scalars(select(Student).where(Student.student_code == body.student_code, Student.id != sid)).first()
    if clash:
        raise HTTPException(409, "Student ID already exists.")
    s.student_code, s.full_name, s.branch_id = body.student_code, body.full_name, body.branch_id
    _apply_registry(s, body, db, actor)
    db.commit()
    db.refresh(s)
    return student_d(s)


class StatusIn(BaseModel):
    status: Literal["active", "inactive"]


@app.post("/api/students/{sid}/status")
def set_student_status(sid: int, body: StatusIn, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    s = _student(db, sid)
    s.status = body.status
    db.commit()
    return student_d(s)


def _delete_student_events(db: Session, sid: int):
    for e in db.scalars(select(Event).where(Event.student_id == sid)).all():
        db.delete(e)


@app.delete("/api/students/{sid}")
def delete_student(sid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    s = _student(db, sid)
    _delete_student_events(db, sid)  # also removes their alerts (cascade)
    db.delete(s)  # also removes their biometric templates
    db.commit()
    return {"ok": True}


@app.post("/api/students/{sid}/enroll")
async def enroll_student(sid: int, image: UploadFile = File(...), keep_photo: bool = Form(True),
                         db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    s = _student(db, sid)
    if s.status != "active":
        raise HTTPException(409, "Student is deactivated.")
    if s.consent_status != "granted":
        raise HTTPException(409, "Record the person's consent before enrolling a face.")
    result = service.enroll(db, s, await read_upload(image), keep_photo=keep_photo)
    if not result["ok"]:
        raise HTTPException(result.get("status", 422), detail=result)
    audit.log(db, actor, "admin", f"enrolled face template for person {s.id}", 200, f"templates={result['templates']}")
    return {**result, "student": student_d(s)}


def _photo_target(db: Session, sid: int) -> Student:
    s = _student(db, sid)
    if s.status != "active":
        raise HTTPException(409, "Person is deactivated.")
    if s.consent_status != "granted":
        raise HTTPException(409, "Record the person's consent before using their photo.")
    return s


@app.post("/api/students/{sid}/photo/validate")
async def validate_photo(sid: int, image: UploadFile = File(...), db: Session = Depends(get_db),
                         _: str = Depends(require_admin)):
    """Dry run for the preview step: full validation, nothing is stored."""
    s = _photo_target(db, sid)
    p = service.prepare_enrollment(db, s, await read_upload(image))
    if not p["ok"]:
        storable = p["reason"] in service.NOT_READY_REASONS  # may still be saved as a photo, not ready for recognition
        return {"ok": False, "reason": p["reason"], "message": p["message"], "storable": storable,
                "status": "stored_pending_review" if storable else "rejected"}
    return {"ok": True, "status": "ready_for_enrollment", "checks": p["checks"], "has_existing": bool(s.templates), "templates": len(s.templates)}


@app.post("/api/students/{sid}/photos")
async def upload_photo(sid: int, image: UploadFile = File(...), db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Upload and keep a photo WITHOUT enrolling it: no face template is ever created here. Needs recorded consent like every other photo route."""
    s = _photo_target(db, sid)
    result = service.store_photo(db, s, await read_upload(image))
    if not result["ok"]:
        audit.log(db, actor, "admin", f"photo upload rejected for person {s.id}", result.get("status", 422), result["reason"])
        raise HTTPException(result.get("status", 422), detail=result)
    audit.log(db, actor, "admin", f"photo stored for person {s.id}", 200, f"status={result['status']} reason={result.get('reason', '-')}")
    return {**result, "student": student_d(s)}


@app.post("/api/students/{sid}/photos/{pid}/enroll")
def enroll_stored_photo(sid: int, pid: int, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Enroll a stored photo (the explicit second step). Consent is checked first; a template is created only if every existing quality check passes."""
    s = _photo_target(db, sid)
    photo = db.get(ReferencePhoto, pid)
    if not photo or photo.student_id != s.id:
        raise HTTPException(404, "Photo not found.")
    result = service.enroll_from_photo(db, s, photo)
    if not result["ok"]:
        audit.log(db, actor, "admin", f"enrollment from stored photo rejected for person {s.id}", result.get("status", 422) if isinstance(result.get("status"), int) else 422, result["reason"])
        raise HTTPException(result["status"] if isinstance(result.get("status"), int) else 422, detail=result)
    audit.log(db, actor, "admin", f"enrolled face template from stored photo for person {s.id}", 200, f"templates={result['templates']}")
    return {**result, "student": student_d(s)}


@app.put("/api/students/{sid}/photo")
async def replace_photo(sid: int, image: UploadFile = File(...), db: Session = Depends(get_db),
                        actor: str = Depends(require_admin)):
    """Replace the reference photo and face template atomically; the old ones stay if anything fails."""
    s = _photo_target(db, sid)
    result = service.replace_reference(db, s, await read_upload(image))
    if not result["ok"]:
        audit.log(db, actor, "admin", f"photo replacement rejected for person {s.id}", result.get("status", 422), result["reason"])
        raise HTTPException(result.get("status", 422), detail=result)
    audit.log(db, actor, "admin", f"photo replaced for person {s.id}", 200,
              f"templates {result['before']['templates']}->{result['templates']}, photos {result['before']['photos']}->1")
    return {**result, "student": student_d(s)}


@app.delete("/api/students/{sid}/templates")
def delete_templates(sid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    s = _student(db, sid)
    service.delete_biometrics(db, s)  # templates and reference photos
    db.commit()
    db.refresh(s)
    return student_d(s)


@app.get("/api/students/{sid}/photos/{pid}")
def reference_photo(sid: int, pid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    p = db.get(ReferencePhoto, pid)
    if not p or p.student_id != sid:
        raise HTTPException(404, "Photo not found.")
    return Response(crypto.decrypt(p.image), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.delete("/api/biometrics")
def delete_all_templates(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    n = db.query(FaceTemplate).delete()
    db.query(ReferencePhoto).delete()
    db.commit()
    return {"deleted_templates": n}


# ---------------------------------------------------------------- person-specific rules
class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["cross_site", "watch_site"]
    branch_id: Optional[int] = None
    camera_id: Optional[int] = None
    exempt_branch_ids: list[int] = []
    priority: Literal["normal", "high"] = "normal"
    enabled: bool = True
    starts_at: Optional[str] = None
    expires_at: Optional[str] = None


def _fill_rule(r: WatchRule, body: RuleIn, db: Session) -> None:
    if body.branch_id and not db.get(Branch, body.branch_id) or body.camera_id and not db.get(Camera, body.camera_id):
        raise HTTPException(400, "Unknown site or camera.")
    r.name, r.kind, r.branch_id, r.camera_id = body.name, body.kind, body.branch_id, body.camera_id
    r.exempt_branch_ids = ",".join(str(i) for i in sorted(set(body.exempt_branch_ids)))
    r.priority, r.enabled = body.priority, body.enabled
    r.starts_at, r.expires_at = _parse_day(body.starts_at), _parse_day(body.expires_at)


@app.post("/api/students/{sid}/rules", status_code=201)
def create_rule(sid: int, body: RuleIn, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    s = _student(db, sid)
    r = WatchRule(student_id=s.id)
    _fill_rule(r, body, db)
    db.add(r)
    db.commit()
    return rule_d(r)


@app.put("/api/rules/{rid}")
def update_rule(rid: int, body: RuleIn, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    r = db.get(WatchRule, rid)
    if not r:
        raise HTTPException(404, "Rule not found.")
    _fill_rule(r, body, db)
    db.commit()
    return rule_d(r)


@app.delete("/api/rules/{rid}")
def delete_rule(rid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    r = db.get(WatchRule, rid)
    if not r:
        raise HTTPException(404, "Rule not found.")
    db.delete(r)
    db.commit()
    return {"ok": True}


@app.post("/api/admin/purge-events")
def purge_events(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    n = db.query(Event).delete()  # alerts cascade
    db.commit()
    return {"deleted_events": n}


@app.post("/api/admin/retention-run")
def run_retention(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return {"deleted_events": service.purge_old_events(db), "retention_days": settings.retention_days,
            "expired_registry_cleared": service.purge_expired_registry(db)}


@app.post("/api/admin/reset-demo")
def reset_demo(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    """Delete ALL data (including biometric templates) and re-seed the fictional dataset. Off unless ALLOW_DEMO_RESET=true: on a real installation
    one click here would erase every enrolled person, consent record, camera and branch."""
    if not settings.allow_demo_reset:
        raise HTTPException(403, "Demo reset is disabled on this system because it would erase enrolled people, consent records and cameras. "
                                 "A demo machine can enable it with ALLOW_DEMO_RESET=true.")
    for m in (Alert, Event, FaceTemplate, ReferencePhoto, WatchRule, Student, Camera, Branch):
        db.query(m).delete()
    db.commit()
    dbm.seed(db)
    live.manager.sync()
    return {"ok": True}


# ---------------------------------------------------------------- cameras
@app.get("/api/cameras/health")
def cameras_health(db: Session = Depends(get_db), _: str = Depends(require_user)):
    """Per-camera health from real worker/heartbeat observations (see health.py)."""
    return [{**health.snapshot(c, live.manager.running(c.id)), "pipeline": live.manager.metrics(c.id)} for c in db.scalars(select(Camera).order_by(Camera.id))]


@app.get("/api/cameras/local-devices")
def local_devices(max_index: int = 4, actor: str = Depends(require_admin), db: Session = Depends(get_db)):
    """Which USB cameras on this computer can really be opened right now (devices held by a running worker are not touched)."""
    claims = live.manager.claims()
    found = live.probe_devices(min(max(max_index, 0), live.MAX_DEVICE_INDEX), skip=claims)
    audit.log(db, actor, "admin", "local camera devices probed", 200, f"available={[d['index'] for d in found if d['available'] is True]}")
    return {"devices": found, "note": "Only devices that actually opened and delivered a frame are listed as available. "
                                      "Whether several USB cameras work at the same time depends on this computer's hardware, USB bandwidth and drivers."}


@app.get("/api/cameras")
def cameras(db: Session = Depends(get_db), _: str = Depends(require_user)):
    return [camera_d(c, db) for c in db.scalars(select(Camera).order_by(Camera.id))]


class CameraIn(BaseModel):
    district: Optional[str] = Field(None, max_length=80)  # configured location label ("" clears it); not verified until an administrator confirms it
    district_verified: Optional[bool] = None  # True = "this is really the camera's district" (needs a district); False withdraws the confirmation
    branch_id: Optional[int] = None
    status: Optional[Literal["online", "offline"]] = None  # webcam slot only
    name: Optional[str] = Field(None, max_length=80)
    code: Optional[str] = Field(None, max_length=16)
    source: Optional[camerasetup.SourceIn] = None  # the Connect Camera form (preferred); source_type / source_url are the older, plain way
    source_type: Optional[Literal["simulated", "video_file", "ip", "local_device", "webcam", "none"]] = None
    # ip: rtsp/http(s) URL; video_file: file in demo_media; local_device: USB camera index on THIS computer (0-9)
    source_url: Optional[str] = Field(None, max_length=500)


@app.put("/api/cameras/{cid}")
def update_camera(cid: int, body: CameraIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    c = db.get(Camera, cid)
    if not c:
        raise HTTPException(404, "Camera not found.")
    if body.district is not None:
        new = " ".join(body.district.split()) or None
        if new != c.district:
            old, c.district = c.district, new
            was_confirmed = c.district_verified_at is not None
            c.district_verified_at = c.district_verified_by = None  # a different label is a different claim: it has to be confirmed again
            db.commit()
            audit.log(db, actor, "admin", f"camera {c.code} district label changed", 200,
                      f"{old or '(none)'} -> {new or '(none)'} (configured label, not verified{'; earlier confirmation withdrawn' if was_confirmed else ''})")
    if body.district_verified is not None:
        if body.district_verified:
            if not c.district:
                raise HTTPException(422, "Set the camera's district first, then confirm it.")
            c.district_verified_at, c.district_verified_by = utcnow(), actor[:64]
            db.commit()
            audit.log(db, actor, "admin", f"camera {c.code} district confirmed", 200, f"{c.district} (confirmed by an administrator as this camera's real district)")
        elif c.district_verified_at is not None:
            c.district_verified_at = c.district_verified_by = None
            db.commit()
            audit.log(db, actor, "admin", f"camera {c.code} district confirmation withdrawn", 200, f"{c.district or '(none)'}")
    if body.branch_id is not None:
        if not db.get(Branch, body.branch_id):
            raise HTTPException(400, "Unknown branch.")
        c.branch_id = body.branch_id
    if body.name is not None or body.code is not None:
        name = " ".join((body.name if body.name is not None else c.name).split())
        code = (body.code if body.code is not None else c.code).strip().upper()
        if not name:
            raise HTTPException(422, "The camera needs a name.")
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,15}", code):
            raise HTTPException(422, "The camera ID must be 2-16 letters, digits or hyphens, such as CAM-01.")
        if code != c.code and db.scalar(select(Camera.id).where(Camera.code == code, Camera.id != c.id)):
            raise HTTPException(409, f"Another camera already uses the ID {code}.")
        if (name, code) != (c.name, c.code):
            audit.log(db, actor, "admin", f"camera {c.code} renamed", 200, f"{c.code} {c.name} -> {code} {name}")
            c.name, c.code = name, code
    if body.source is not None:
        existing = crypto.decrypt_text(c.source_url_enc) if c.source_url_enc and c.source_type == "ip" else None
        try:
            kind, value = camerasetup.resolve(body.source, existing)
        except camerasetup.SetupError as e:
            raise HTTPException(422, str(e)) from None
        body.source_type, body.source_url = kind, value
    if body.source_type is not None:
        kind = body.source_type
        url = (body.source_url or "").strip()
        if kind in ("video_file", "ip", "local_device") and not url:
            raise HTTPException(422, "A source URL / file name / device index is required for this source type.")
        if kind == "local_device":
            idx = live.valid_device_index(url)
            if idx is None:
                raise HTTPException(422, f"USB camera index must be a number from 0 to {live.MAX_DEVICE_INDEX}.")
            others = [x for x in db.scalars(select(Camera).where(Camera.source_type == "local_device", Camera.id != c.id))
                      if x.source_url_enc and crypto.decrypt_text(x.source_url_enc) == str(idx)]
            owner = live.manager.device_owner(idx)
            if others or (owner is not None and owner != c.id):
                who = others[0].code if others else f"camera #{owner}"
                raise HTTPException(409, f"USB camera device {idx} is already assigned to {who}. A device can serve only one camera.")
            url = str(idx)
        if kind == "ip" and not url.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
            raise HTTPException(422, "IP camera URL must start with rtsp://, rtsps://, http:// or https://.")
        if kind == "ip":  # one physical stream, one camera: refuse a second camera on the same recorder channel
            ident = camerasetup.stream_identity(url)
            mine = camerasetup.stream_identity(crypto.decrypt_text(c.source_url_enc)) if c.source_url_enc and c.source_type == "ip" else None
            if ident and ident != mine:
                for o in db.scalars(select(Camera).where(Camera.source_type == "ip", Camera.id != c.id)):
                    if o.source_url_enc and camerasetup.stream_identity(crypto.decrypt_text(o.source_url_enc)) == ident:
                        raise HTTPException(409, f"{o.code} already shows this stream (same recorder and channel). Each camera needs its own channel.")
        if kind == "video_file" and not live.resolve_media(url):
            raise HTTPException(422, "Video file not found in backend/demo_media.")
        health.reset(c.id)  # old health history described a different source
        c.source_type = kind
        c.source_url_enc = crypto.encrypt_text(url) if kind in ("video_file", "ip", "local_device") else None
        c.status = {"simulated": "demo", "video_file": "offline", "ip": "offline", "local_device": "offline",
                    "webcam": "offline", "none": "offline"}[kind]
        audit.log(db, actor, "admin", f"camera {c.code} source set to {kind}", 200, f"host={camerasetup.public_host(kind, url) or '-'} (credentials are never recorded)")
    if body.status is not None:
        if c.source_type != "webcam":
            raise HTTPException(400, "Only the browser webcam slot has a manual status.")
        went_offline = body.status == "offline" and c.status != "offline"
        # Pressing Start is ALWAYS a fresh start, even if a stale "online" flag survived a closed page or a restart: it opens the
        # start-up grace period, and frames from before this start can never make the new session look live.
        starting = body.status == "online"
        c.status = body.status
        db.commit()
        if starting:
            tr = health.get_tracker(c.id, "webcam")
            tr.on_connected()
            with tr.lock:
                tr.last_frame_at = None
        if went_offline:  # e.g. webcam unplugged / permission revoked / stopped
            health.get_tracker(c.id, "webcam").on_lost("webcam stopped, unplugged or permission revoked in the browser")
            service.technical(db, c, "Camera disconnected or stopped; no recognition performed.", bypass_cooldown=True)
    db.commit()
    db.refresh(c)
    if body.source_type is not None:
        live.manager.sync(restart=(c.id,))  # Save and connect always starts a fresh worker (also when the address is unchanged, e.g. after a parked login failure)
    hub.publish({"type": "camera", "id": c.id, "code": c.code, "status": c.status}, c.organization_id)
    return camera_d(c, db)


class TestIn(BaseModel):
    camera_id: Optional[int] = None  # an existing camera: a blank password keeps its saved one
    source: camerasetup.SourceIn


@app.post("/api/cameras/test-source")
async def test_camera_source(body: TestIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Try a camera source without saving anything: network, stream and one real picture. Credentials are never echoed or logged."""
    cam = db.get(Camera, body.camera_id) if body.camera_id else None
    if body.camera_id and cam is None:
        raise HTTPException(404, "Camera not found.")
    existing = crypto.decrypt_text(cam.source_url_enc) if cam and cam.source_url_enc and cam.source_type == "ip" else None
    try:
        kind, value = camerasetup.resolve(body.source, existing)
    except camerasetup.SetupError as e:
        return {"ok": False, "stage": "form", "message": str(e), "checked": False}
    if kind == "local_device":
        owner = live.manager.device_owner(int(value))
        if owner is not None and (cam is None or owner != cam.id):
            return {"ok": False, "stage": "open", "message": f"USB device {value} is already in use by another camera channel.", "checked": False}
        if cam is not None and owner == cam.id:
            return {"ok": True, "stage": "none", "checked": False, "message": "This camera channel is already reading that USB device right now; disconnect it first to run a separate test."}
    secrets = ()
    if body.source.password:
        secrets = (body.source.password.get_secret_value(),)
    result = await asyncio.to_thread(camerasetup.test_source, kind, value, secrets)
    audit.log(db, actor, "admin", "camera source tested", 200, f"camera={cam.code if cam else 'new'} kind={kind} host={camerasetup.public_host(kind, value) or '-'} ok={result.get('ok')}")
    return result


@app.post("/api/nvr/probe")
async def nvr_probe(body: nvr.ProbeIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Test ONE recorder channel and return a preview. The browser asks for the channels one after another."""
    result = await asyncio.to_thread(nvr.probe, db, body)
    where = f"recorder #{body.nvr_id}" if body.nvr_id else f"host={body.host}:{body.port}"
    audit.log(db, actor, "admin", "recorder channel tested", 200, f"{where} channel={body.channel} status={result['status']}")
    return result


@app.get("/api/nvr/devices")
def nvr_devices(db: Session = Depends(get_db), _: str = Depends(require_user)):
    """Registered recorders with their channels and the cameras that show them. Never a password."""
    return [nvr.device_d(db, d) for d in db.scalars(select(dbm.NvrDevice).order_by(dbm.NvrDevice.id))]


@app.get("/api/nvr/storage-summary")
def nvr_storage_summary(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    """Disk capacity per online recorder for the Dashboard (cached: see playback.storage_summary). Administrators only, like every other recorder-data route. Nothing is changed on any recorder."""
    return playback.storage_summary(db)


@app.get("/api/system/resources")
def system_resources(_: str = Depends(require_user)):
    """CPU, memory and network rate of the computer running this server (measured, not estimated)."""
    return sysmon.resources()


def _device(db: Session, did: int) -> "dbm.NvrDevice":
    d = db.get(dbm.NvrDevice, did)
    if d is None:
        raise HTTPException(404, "Recorder not found.")
    return d


@app.post("/api/nvr/devices")
def nvr_add(body: nvr.DeviceIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Register a recorder once: its address and login are reused for every channel."""
    return nvr.device_d(db, nvr.create_device(db, body, actor))


@app.put("/api/nvr/devices/{did}")
def nvr_edit(did: int, body: nvr.DeviceEdit, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    d = _device(db, did)
    moved = nvr.edit_device(db, d, body, actor)
    if moved:
        live.manager.sync(restart=tuple(moved))
    db.refresh(d)
    return nvr.device_d(db, d)


@app.delete("/api/nvr/devices/{did}")
def nvr_remove(did: int, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Remove the recorder record and its saved login. Its cameras, their names, sites and history are kept (disconnect them separately)."""
    d = _device(db, did)
    name, host = d.name, f"{d.host}:{d.port}"
    db.delete(d)
    db.commit()
    recorder_monitor.monitor.forget(did)  # its live status no longer describes anything
    audit.log(db, actor, "admin", f"recorder {name} removed", 200, f"host={host}; cameras kept")
    return {"ok": True}


@app.post("/api/nvr/devices/{did}/check")
async def nvr_check(did: int, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Connect / refresh status: one login to the recorder's web service."""
    d = _device(db, did)
    r = await asyncio.to_thread(nvr.check_device, db, d, False)
    audit.log(db, actor, "admin", f"recorder {d.name} status checked", 200, f"status={d.status}")
    db.refresh(d)
    return {**r, "device": nvr.device_d(db, d)}


@app.post("/api/nvr/devices/{did}/discover")
async def nvr_discover(did: int, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Ask the recorder for all its channels (count, titles, connected/disconnected/empty). Nothing is mapped."""
    d = _device(db, did)
    r = await asyncio.to_thread(nvr.check_device, db, d, True)
    audit.log(db, actor, "admin", f"recorder {d.name} channels discovered", 200, f"status={d.status} channels={d.channel_count}")
    db.refresh(d)
    return {**{k: v for k, v in r.items() if k != "channels"}, "device": nvr.device_d(db, d)}


# ---------------------------------------------------------------- recorder playback (search, calendar, storage, clip export). Administrators only: recordings are evidence.
@app.get("/api/nvr/devices/{did}/capabilities")
def nvr_capabilities(did: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return playback.capabilities(_device(db, did))


@app.get("/api/nvr/devices/{did}/recordings")
def nvr_recordings(did: int, channel: int, start: str, end: str, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return playback.search(_device(db, did), channel, playback.parse_utc(start), playback.parse_utc(end), db)


@app.get("/api/nvr/devices/{did}/calendar")
def nvr_calendar(did: int, channel: int, year: int, month: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return playback.calendar(_device(db, did), channel, year, month, db)


@app.get("/api/nvr/devices/{did}/storage")
def nvr_storage(did: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return playback.storage(_device(db, did))


class ExportIn(BaseModel):
    channel: int = Field(ge=1, le=256)
    start: str
    end: str


@app.post("/api/nvr/devices/{did}/exports")
def nvr_export(did: int, body: ExportIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    return playback.export_clip(db, _device(db, did), body.channel, playback.parse_utc(body.start), playback.parse_utc(body.end), actor)


class ScanIn(BaseModel):
    channel: Optional[int] = Field(None, ge=1, le=256)


@app.post("/api/nvr/devices/{did}/scan")
def nvr_scan(did: int, body: ScanIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Refresh: ask the scanner to read the recorder's recording list soon (rate-limited; metadata only)."""
    d = _device(db, did)
    if not d.scan_enabled:
        raise HTTPException(409, "Automatic recording discovery is switched off for this recorder. Switch it on first.")
    if not d.enabled:
        raise HTTPException(409, f"{d.name} is disconnected. Connect it first.")
    try:
        recording_scan.scanner.manual(d.id, body.channel)
    except recording_scan.RateLimited as e:
        raise HTTPException(429, str(e)) from None
    audit.log(db, actor, "admin", f"recorder {d.name} recording list refresh requested", 200, f"channel={body.channel or 'all'}")
    return {"queued": True, "message": "The recorder's recording list will be read in the background."}


@app.get("/api/nvr/devices/{did}/scan-status")
def nvr_scan_status(did: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    d = _device(db, did)
    chans = recording_scan.scan_channels(db, d)
    return {"recorder": d.name, "scan_enabled": bool(d.scan_enabled), "interval_s": settings.recording_scan_interval_s, "backfill_days": settings.recording_backfill_days,
            "note": ("" if chans else "No channels are known yet: discover the recorder's channels first."),
            "channels": [recording_scan.channel_status(db, d, c, recording_scan.scanner.is_scanning(d.id, c)) for c, _s in chans]}


@app.get("/api/nvr/devices/{did}/recording-status")
def nvr_recording_status(did: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    """Recording management view of one recorder: disks, each channel's schedule, and what the index says is available. Each part reports its own failure."""
    return playback.recording_status(db, _device(db, did))


@app.get("/api/nvr/devices/{did}/configure-url")
def nvr_configure_url(did: int, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """SmartPSS "Device Configuration": the recorder's own web page, where its recording schedule and other settings are changed. Opening it is recorded."""
    d = _device(db, did)
    try:
        url = nvr.configure_url(d)
    except camerasetup.SetupError as e:
        raise HTTPException(422, str(e)) from None
    audit.log(db, actor, "admin", f"recorder {d.name} configuration page opened", 200, f"host={d.host}:{d.http_port} (no credentials are passed on)")
    return {"url": url, "note": "The recorder's page asks for its own login. Settings changed there are not read back by this application until the next refresh."}


class PlayIn(BaseModel):
    channels: list[int] = Field(min_length=1, max_length=6)
    start: str
    speed: float = 1.0


class PlayControl(BaseModel):
    action: Literal["play", "pause", "seek", "speed"]
    position: Optional[str] = None
    speed: Optional[float] = None


def _play_call(fn, *a):
    try:
        return fn(*a)
    except playback_stream.PlaybackError as e:
        raise HTTPException(409 if "At most" in str(e) else 404 if "No such" in str(e) else 422, str(e)) from None


@app.post("/api/nvr/devices/{did}/playback")
def nvr_playback_start(did: int, body: PlayIn, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Open playback of one or several channels at the same moment (a group). Pictures come from /api/nvr/playback/{group}/{player}/frame."""
    d = _device(db, did)
    if len(set(body.channels)) != len(body.channels):
        raise HTTPException(422, "Each channel can be played once.")
    out = playback.start_playback(db, d, body.channels, playback.parse_utc(body.start), body.speed, actor)
    audit.log(db, actor, "admin", f"recorder playback opened {d.name}", 200, f"channels={body.channels} from={body.start}")
    return out


@app.post("/api/nvr/playback/{gid}/control")
def nvr_playback_control(gid: str, body: PlayControl, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    org = db.info.get("org_id") or 0
    return _play_call(playback_stream.manager.control, gid, org, body.action, playback.parse_utc(body.position) if body.position else None, body.speed)


@app.get("/api/nvr/playback/{gid}")
def nvr_playback_status(gid: str, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return _play_call(playback_stream.manager.status, gid, db.info.get("org_id") or 0)


@app.get("/api/nvr/playback/{gid}/{pid}/frame")
def nvr_playback_frame(gid: str, pid: str, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    jpeg = _play_call(playback_stream.manager.frame, gid, pid, db.info.get("org_id") or 0)
    if jpeg is None:
        raise HTTPException(404, "No picture yet.")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.delete("/api/nvr/playback/{gid}")
def nvr_playback_close(gid: str, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    _play_call(playback_stream.manager.close, gid, db.info.get("org_id") or 0)
    return {"ok": True}


@app.get("/api/nvr/exports")
def nvr_exports(limit: int = 100, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return playback.exports(db, limit)


@app.get("/api/nvr/exports/{eid}/download")
def nvr_export_download(eid: int, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    x, p = playback.file_for(db, eid)
    if not playback.verify(x, p):  # evidence that no longer matches its recorded hash is never handed out as the original
        audit.log(db, actor, "admin", f"recording export {eid} download refused", 409, "stored file no longer matches its SHA-256")
        raise HTTPException(409, "The stored clip no longer matches the hash recorded when it was exported, so it is not released.")
    audit.log(db, actor, "admin", f"recording export {eid} downloaded", 200, f"sha256={x.sha256[:16]}")
    return FileResponse(p, filename=f"clip-{x.id}-ch{x.channel}{x.extension}", headers={"X-Evidence-SHA256": x.sha256, "Cache-Control": "no-store"})

@app.post("/api/nvr/apply")
def nvr_apply(body: nvr.ApplyIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Map the reviewed channels to cameras (existing, or new at a site the administrator chose). All or nothing."""
    ids = nvr.apply(db, body, actor)
    live.manager.sync(restart=tuple(ids))
    out = []
    for cid in ids:
        c = db.get(Camera, cid)
        db.refresh(c)
        hub.publish({"type": "camera", "id": c.id, "code": c.code, "status": c.status}, c.organization_id)
        out.append(camera_d(c, db))
    return out


@app.post("/api/cameras/disconnect-demo")
def disconnect_demo_cameras(db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """One click for an existing installation: every channel set to simulated or prerecorded footage becomes 'not connected'.
    Real sources, names, sites, districts and all recorded events are left exactly as they are."""
    changed = []
    for c in db.scalars(select(Camera).where(Camera.source_type.in_(("simulated", "video_file"))).order_by(Camera.id)):
        health.reset(c.id)
        changed.append(f"{c.code} ({c.source_type})")
        c.source_type, c.source_url_enc, c.status = "none", None, "offline"
    db.commit()
    audit.log(db, actor, "admin", "demo footage removed from camera channels", 200, ", ".join(changed) or "none were set to demo footage")
    live.manager.sync()
    return {"changed": len(changed), "cameras": [camera_d(c, db) for c in db.scalars(select(Camera).order_by(Camera.id))]}


@app.get("/api/cameras/{cid}/source")
def camera_source(cid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    """The saved connection settings for the edit form: everything except the password."""
    c = db.get(Camera, cid)
    if not c:
        raise HTTPException(404, "Camera not found.")
    stored = crypto.decrypt_text(c.source_url_enc) if c.source_url_enc else None
    return {**camerasetup.describe(c.source_type, stored), "source_type": c.source_type, "name": c.name, "code": c.code, "branch_id": c.branch_id}


@app.post("/api/cameras/{cid}/disconnect")
def disconnect_camera(cid: int, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Remove the camera source: the worker stops, the saved address (and any password in it) is erased, the channel shows 'ready to connect'."""
    c = db.get(Camera, cid)
    if not c:
        raise HTTPException(404, "Camera not found.")
    was = c.source_type
    health.reset(c.id)
    c.source_type, c.source_url_enc, c.status = "none", None, "offline"
    db.commit()
    audit.log(db, actor, "admin", f"camera {c.code} disconnected", 200, f"previous source: {was}")
    live.manager.sync()
    hub.publish({"type": "camera", "id": c.id, "code": c.code, "status": c.status}, c.organization_id)
    db.refresh(c)
    return camera_d(c, db)


@app.get("/api/cameras/{cid}/frame")
def camera_frame(cid: int, db: Session = Depends(get_db), _: str = Depends(require_user)):
    """One current JPEG frame. The camera wall polls this instead of holding a never-ending MJPEG connection open: a browser
    allows only ~6 connections per server, and long-lived streams used them all, leaving the dashboard stuck on Loading."""
    c = db.get(Camera, cid)
    if not c or c.source_type == "webcam":
        raise HTTPException(404, "No server-side frames for this camera.")
    if c.source_type == "simulated":
        frame = simulated.render(c.id, c.code, c.name)
    else:
        meta = live.manager.latest_meta(c.id)  # only a fresh picture from the real source; never a generated stand-in
        if meta is None:
            raise HTTPException(404, "No fresh picture from this camera.")
        frame, seq, age_ms = meta
        # how old this picture is, and which one it is: lets a client (or the latency check) see what it is really being shown
        return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Frame-Age-Ms": str(age_ms), "X-Frame-Seq": str(seq),
                                                                  "Access-Control-Expose-Headers": "X-Frame-Age-Ms, X-Frame-Seq"})
    return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/cameras/{cid}/stream")
async def stream(cid: int, request: Request, db: Session = Depends(get_db), _: str = Depends(require_user)):
    c = db.get(Camera, cid)
    if not c or c.source_type == "webcam":
        raise HTTPException(404, "No server-side stream for this camera.")
    cam_id, code, name, kind = c.id, c.code, c.name, c.source_type

    async def gen():
        while not await request.is_disconnected():
            frame = simulated.render(cam_id, code, name) if kind == "simulated" else live.manager.latest(cam_id)
            if frame is None:
                await asyncio.sleep(0.5)
                continue
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
            await asyncio.sleep(0.15)

    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")


@app.post("/api/recognize")
async def recognize(camera_id: int = Form(...), input_source: Literal["live", "lab-test"] = Form("lab-test"),
                    image: UploadFile = File(...), db: Session = Depends(get_db), _: str = Depends(require_admin),
                    client_width: Optional[int] = Form(None, ge=1, le=20000), client_height: Optional[int] = Form(None, ge=1, le=20000),
                    client_brightness: Optional[float] = Form(None, ge=0, le=255)):
    cam = db.get(Camera, camera_id)
    if not cam:
        raise HTTPException(404, "Camera not found.")
    data = await read_upload(image)
    if cam.source_type == "webcam" and input_source == "live" and cam.status == "online":
        health.get_tracker(cam.id, "webcam").on_frame()  # a real frame from the browser webcam arrived
    client = {"width": client_width, "height": client_height, "brightness": client_brightness} if client_width else None
    return service.recognize(db, cam, data, input_source, client=client)


# ---------------------------------------------------------------- events / alerts
@app.get("/api/events")
def events(branch_id: Optional[int] = None, date_from: Optional[str] = None, date_to: Optional[str] = None,
           limit: int = 50, offset: int = 0, q: Optional[str] = None, real_only: bool = False, outcome: Optional[str] = None,
           camera_id: Optional[int] = None, student_id: Optional[int] = None, alert_status: Optional[str] = None,
           db: Session = Depends(get_db), _: str = Depends(require_user)):
    """Searchable recognition history. q matches person ID/name and camera code/name."""
    s = filtered_events(branch_id, date_from, date_to)
    if real_only:  # hide seeded sample rows (their times are illustrative, not detections)
        s = s.where(Event.input_source != "sample")
    if outcome:
        s = s.where(Event.outcome == outcome)
    if camera_id:
        s = s.where(Event.camera_id == camera_id)
    if student_id:
        s = s.where(Event.student_id == student_id)
    if q and q.strip():
        like = f"%{q.strip()[:60]}%"
        s = s.outerjoin(Student, Event.student_id == Student.id).join(Camera, Event.camera_id == Camera.id).where(
            or_(Student.student_code.ilike(like), Student.full_name.ilike(like), Camera.code.ilike(like), Camera.name.ilike(like)))
    if alert_status:
        s = s.join(Alert, Alert.event_id == Event.id).where(Alert.status == alert_status)
    rows = db.scalars(s.order_by(Event.ts.desc()).offset(max(offset, 0)).limit(min(limit, 500))).all()
    al = {a.event_id: a for a in db.scalars(select(Alert).where(Alert.event_id.in_([e.id for e in rows])))} if rows else {}
    return [{**service.event_dict(e, al[e.id].status if e.id in al else None), "alert": {"id": al[e.id].id, "status": al[e.id].status, "kind": al[e.id].kind}
             if e.id in al else None} for e in rows]


@app.get("/api/person-history")
def person_history(student_id: Optional[int] = None, q: Optional[str] = None, district: Optional[str] = None,
                   camera_id: Optional[int] = None, branch_id: Optional[int] = None, date_from: Optional[str] = None,
                   date_to: Optional[str] = None, order: Literal["asc", "desc"] = "asc", limit: int = 100, offset: int = 0,
                   db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    """Sighting history of registered people. Administrators only; every search is audited.

    Only people who are CURRENTLY eligible (consent granted, approved, active, in date) have a history; sightings come
    from the live recognition pipeline (stored events), never from manual tests or sample data, and never for unknown faces.
    Stored video is not searched: there is no recording or video-analysis workflow in this system.
    """
    now = utcnow()
    people = {p.id: p for p in db.scalars(select(Student))}
    eligible = [i for i, p in people.items() if service.monitoring_state(p, now) == "Active"]
    restricted = None
    if student_id is not None:
        if student_id not in people:
            raise HTTPException(404, "Person not found.")
        if student_id not in eligible:
            restricted = service.monitoring_state(people[student_id], now)
    items: list[dict] = []
    if restricted is None:
        sel = (select(Event).join(Camera, Camera.id == Event.camera_id)
               .where(Event.input_source == "live", Event.outcome.in_(service.SIGHTING_OUTCOMES),
                      Event.student_id.in_(eligible or [-1])))
        if student_id is not None:
            sel = sel.where(Event.student_id == student_id)
        if district:
            sel = sel.where(Camera.district == district)
        if camera_id:
            sel = sel.where(Event.camera_id == camera_id)
        if branch_id:
            sel = sel.where(Event.observed_branch_id == branch_id)
        if (d := parse_day(date_from)):
            sel = sel.where(Event.ts >= d)
        if (d := parse_day(date_to, True)):
            sel = sel.where(Event.ts < d)
        if q and q.strip():
            like = f"%{q.strip()[:60]}%"
            sel = sel.join(Student, Student.id == Event.student_id).where(or_(Student.student_code.ilike(like), Student.full_name.ilike(like)))
        sel = sel.order_by(Event.ts.asc() if order == "asc" else Event.ts.desc(), Event.id.asc() if order == "asc" else Event.id.desc())
        rows = db.scalars(sel.offset(max(offset, 0)).limit(min(limit, 500))).all()
        alerts_by_event = {a.event_id: a for a in db.scalars(select(Alert).where(Alert.event_id.in_([e.id for e in rows])))} if rows else {}
        for e in rows:
            a = alerts_by_event.get(e.id)
            verification = ("confirmed" if a and a.status == "confirmed" else
                            "rejected" if a and a.status in ("dismissed", "false_positive") else "provisional")
            d = service.event_dict(e, a.status if a else None)
            items.append({
                "message": d["message"], "match_status": d["match_status"], "evidence_info": d["evidence_info"],
                "event_id": e.id, "ts": d["ts"], "person": d["student"], "camera": d["camera"], "site": d["observed_branch"],
                "registered_site": d["registered_branch"], "outcome": e.outcome, "rule_name": e.rule_name,
                "similarity": e.similarity, "verification": verification,
                "verified_by": a.reviewer if a and verification != "provisional" else None,
                "verified_at": service.iso(a.reviewed_at) if a and verification != "provisional" else None,
                "alert": {"id": a.id, "status": a.status} if a else None,
                "evidence": {"available": e.evidence is not None,
                             "url": f"/api/events/{e.id}/evidence" if e.evidence is not None else None},
            })
    audit.log(db, actor, "admin", "person history search", 200,
              f"person={student_id} district={district!r} camera={camera_id} site={branch_id} "
              f"dates={date_from or '-'}..{date_to or '-'} text_query={'yes' if q else 'no'} order={order} "
              f"results={len(items)} restricted={restricted or 'no'}")
    return {"items": items, "count": len(items), "restricted": restricted, "timezone": "UTC (timestamps end in Z)",
            "sources": {"stored_live_events": True, "recorded_video_search": False,
                        "note": "Only stored recognition events from live cameras are searched. No video recordings are kept or analysed, "
                                "so nothing can be found in past footage."},
            "notice": "Each entry is a provisional match candidate that needs human verification. It is not proof of identity, "
                      "location or wrongdoing. District labels are configured, not verified."}


def _audit_select(actor, q, date_from, date_to):
    s = select(dbm.AuditLog)
    if actor:
        s = s.where(dbm.AuditLog.actor == actor)
    if q:
        s = s.where(dbm.AuditLog.action.ilike(f"%{q[:60]}%"))
    if (d := parse_day(date_from)):
        s = s.where(dbm.AuditLog.ts >= d)
    if (d := parse_day(date_to, True)):
        s = s.where(dbm.AuditLog.ts < d)
    return s


@app.get("/api/audit")
def audit_log(limit: int = 100, offset: int = 0, actor: Optional[str] = None, q: Optional[str] = None,
              date_from: Optional[str] = None, date_to: Optional[str] = None,
              db: Session = Depends(get_db), _: str = Depends(require_admin)):
    rows = db.scalars(_audit_select(actor, q, date_from, date_to).order_by(dbm.AuditLog.id.desc()).offset(max(offset, 0)).limit(min(limit, 500))).all()
    return [{"id": r.id, "ts": service.iso(r.ts), "actor": r.actor, "role": r.role, "action": r.action,
             "status_code": r.status_code, "detail": r.detail} for r in rows]


AUDIT_EXPORT_MAX = 50000


def _csv_cell(v) -> str:
    """A spreadsheet runs a cell that starts with = + - @ as a formula: such text is made harmless with a leading apostrophe."""
    t = "" if v is None else str(v)
    return "'" + t if t[:1] in ("=", "+", "-", "@", "\t", "\r") else t


@app.get("/api/audit/export")
def audit_export(actor: Optional[str] = None, q: Optional[str] = None, date_from: Optional[str] = None, date_to: Optional[str] = None,
                 db: Session = Depends(get_db), user: str = Depends(require_admin)):
    """The audit log of the caller's organization as a CSV file (administrators only; the export itself is recorded in the log)."""
    import csv
    import io
    rows = db.scalars(_audit_select(actor, q, date_from, date_to).order_by(dbm.AuditLog.id.desc()).limit(AUDIT_EXPORT_MAX)).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "time_utc", "actor", "role", "action", "status", "detail"])
    for r in rows:
        w.writerow([r.id, service.iso(r.ts), _csv_cell(r.actor), _csv_cell(r.role), _csv_cell(r.action), r.status_code if r.status_code is not None else "", _csv_cell(r.detail)])
    audit.log(db, user, "admin", "audit log exported", 200, f"rows={len(rows)} actor={actor or '-'} q={(q or '-')[:30]} from={date_from or '-'} to={date_to or '-'}")
    name = f"audit-{utcnow().strftime('%Y%m%d-%H%M%S')}.csv"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


ALERT_KINDS = ("recognition", "cross_branch", "rule_match", "unrecognized")


@app.get("/api/alerts")
def alerts(status: Optional[str] = None, branch_id: Optional[int] = None, date_from: Optional[str] = None,
           date_to: Optional[str] = None, camera_id: Optional[int] = None, district: Optional[str] = None,
           student_id: Optional[int] = None, kind: Optional[str] = None,
           db: Session = Depends(get_db), _: str = Depends(require_user)):
    """One list for every camera. All filters combine (AND); everything is scoped to the caller's organization."""
    if kind and kind not in ALERT_KINDS:
        raise HTTPException(422, f"Unknown alert type; use one of {", ".join(ALERT_KINDS)}.")
    sel = filtered_events(branch_id, date_from, date_to)
    if camera_id:
        sel = sel.where(Event.camera_id == camera_id)
    if student_id:
        sel = sel.where(Event.student_id == student_id)
    if district:
        sel = sel.join(Camera, Camera.id == Event.camera_id).where(Camera.district == district)
    ids = sel.with_only_columns(Event.id)
    q = select(Alert).where(Alert.event_id.in_(ids))
    if status:
        q = q.where(Alert.status == status)
    if kind:
        q = q.where(Alert.kind == kind)
    return [service.alert_dict(a) for a in db.scalars(q.order_by(Alert.created_at.desc()).limit(300))]


@app.get("/api/event-center")
def event_center(days: int = 7, branch_id: Optional[int] = None, db: Session = Depends(get_db), _: str = Depends(require_user)):
    """Unprocessed count, processing rate, by-type counts, a daily trend and the cameras with most waiting alerts (read-only)."""
    return eventcenter.summary(db, days, branch_id)


@app.get("/api/alerts/latest")
def alerts_latest(after_id: Optional[int] = None, db: Session = Depends(get_db), _: str = Depends(require_user)):
    """What a page needs to catch up after it was offline or hidden: pending alerts newer than `after_id` (oldest first, at most
    20). Without after_id it only reports `max_id`, so a freshly opened page does not announce old alerts. Only alerts about
    identified registered people count: unknown faces, technical events and seeded sample rows are never announced."""
    base = select(Alert).join(Event).where(Alert.kind.in_(notify.IDENTITY_KINDS), Event.input_source != "sample")
    max_id = db.scalar(select(func.max(Alert.id)).join(Event).where(Alert.kind.in_(notify.IDENTITY_KINDS), Event.input_source != "sample")) or 0
    if after_id is None:
        return {"max_id": max_id, "items": []}
    rows = db.scalars(base.where(Alert.id > after_id, Alert.status == "pending").order_by(Alert.id).limit(20)).all()
    return {"max_id": max_id, "items": [service.alert_dict(a) for a in rows]}


class Review(BaseModel):
    action: Literal["acknowledge", "reviewed", "confirm", "dismiss", "escalate", "resolve", "false_positive"]
    notes: str = Field("", max_length=2000)


ACTION_STATUS = {"acknowledge": "acknowledged", "reviewed": "reviewed", "confirm": "confirmed",
                 "dismiss": "dismissed", "escalate": "escalated", "resolve": "resolved",
                 "false_positive": "false_positive"}
NOTES_REQUIRED = {"confirm", "escalate", "resolve", "false_positive"}  # consequential actions need a human's written rationale


@app.post("/api/alerts/{aid}/review")
def review_alert(aid: int, body: Review, request: Request, db: Session = Depends(get_db), user: str = Depends(require_user)):
    a = db.get(Alert, aid)
    if not a:
        raise HTTPException(404, "Alert not found.")
    if body.action in NOTES_REQUIRED and not body.notes.strip():
        raise HTTPException(422, "Reviewer notes are required to confirm, escalate, resolve or mark a false positive.")
    a.status, a.reviewer, a.reviewed_at = ACTION_STATUS[body.action], user, utcnow()
    if body.notes.strip() or body.action not in ("acknowledge",):
        a.notes = body.notes
    db.commit()
    audit.log(db, user, request.state.role, f"alert {a.id} -> {a.status}", 200, f"action={body.action}")
    out = service.alert_dict(a)
    hub.publish({"type": "alert_update", "alert_id": a.id, "status": a.status}, a.organization_id)
    return out


SNAPSHOT_STATUS = ("pending", "confirmed", "rejected", "none")
SNAPSHOT_SOURCES = ("live", "demo", "manual")


@app.get("/api/snapshots")
def snapshot_archive(request: Request, date_from: Optional[str] = None, date_to: Optional[str] = None,
                     camera_id: Optional[int] = None, district: Optional[str] = None, branch_id: Optional[int] = None,
                     student_id: Optional[int] = None, q: Optional[str] = None, status: Optional[str] = None,
                     source: Optional[str] = None, availability: Literal["saved", "missing", "all"] = "saved",
                     page: int = 1, page_size: int = 24, db: Session = Depends(get_db), actor: str = Depends(require_user)):
    """Kaydka Sawirrada: search the snapshots that were captured with camera events. Read-only: opening this never captures
    anything. Person filters are administrator-only; events of people who are no longer eligible (consent withdrawn,
    expired, ...) are not listed; seeded samples and camera-failure events never appear."""
    role = request.state.role
    if status and status not in SNAPSHOT_STATUS:
        raise HTTPException(422, f"Unknown status; use one of {', '.join(SNAPSHOT_STATUS)}.")
    if source and source not in SNAPSHOT_SOURCES:
        raise HTTPException(422, f"Unknown source; use one of {', '.join(SNAPSHOT_SOURCES)}.")
    if (student_id is not None or (q and q.strip())) and role != "admin":
        raise HTTPException(403, "Searching by registered person is limited to administrators.")
    page, page_size = max(page, 1), min(max(page_size, 1), 48)
    now = utcnow()
    eligible = [p.id for p in db.scalars(select(Student)) if service.monitoring_state(p, now) == "Active"]
    sel = (select(Event).join(Camera, Camera.id == Event.camera_id).outerjoin(Alert, Alert.event_id == Event.id)
           .where(Event.outcome.in_(service.SIGHTING_OUTCOMES + ("unrecognized",)), Event.input_source != "sample",
                  or_(Event.student_id.is_(None), Event.student_id.in_(eligible or [-1]))))
    if availability == "saved":
        sel = sel.where(Event.evidence.is_not(None))
    elif availability == "missing":
        sel = sel.where(Event.evidence.is_(None))
    if (d := parse_day(date_from)):
        sel = sel.where(Event.ts >= d)
    if (d := parse_day(date_to, True)):
        sel = sel.where(Event.ts < d)
    if camera_id:
        sel = sel.where(Event.camera_id == camera_id)
    if district:
        sel = sel.where(Camera.district == district)
    if branch_id:
        sel = sel.where(Event.observed_branch_id == branch_id)
    if student_id is not None:
        sel = sel.where(Event.student_id == student_id)
    if q and q.strip():
        like = f"%{q.strip()[:60]}%"
        sel = sel.join(Student, Student.id == Event.student_id).where(or_(Student.student_code.ilike(like), Student.full_name.ilike(like)))
    if source:
        sel = sel.where(Event.evidence_source == source) if availability != "missing" else sel
    done, gone = ("confirmed",), ("dismissed", "false_positive")
    if status == "confirmed":
        sel = sel.where(Alert.status == "confirmed")
    elif status == "rejected":
        sel = sel.where(Alert.status.in_(gone))
    elif status == "pending":
        sel = sel.where(Event.student_id.is_not(None), or_(Alert.status.is_(None), Alert.status.not_in(done + gone)))
    elif status == "none":
        sel = sel.where(Event.student_id.is_(None))
    total = db.scalar(select(func.count()).select_from(sel.subquery())) or 0
    rows = db.scalars(sel.order_by(Event.ts.desc(), Event.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    al = {a.event_id: a for a in db.scalars(select(Alert).where(Alert.event_id.in_([e.id for e in rows])))} if rows else {}
    items = [{**service.event_dict(e, al[e.id].status if e.id in al else None), "event_id": e.id,
              "alert": {"id": al[e.id].id, "status": al[e.id].status} if e.id in al else None} for e in rows]
    audit.log(db, actor, role, "snapshot archive search", 200,
              f"availability={availability} camera={camera_id} district={district!r} site={branch_id} person={student_id} "
              f"text_query={'yes' if q else 'no'} status={status} source={source} dates={date_from or '-'}..{date_to or '-'} "
              f"page={page}/{page_size} total={total} shown_events={[e.id for e in rows]}")
    return {"items": items, "total": total, "page": page, "page_size": page_size, "pages": -(-total // page_size),
            "availability": availability, "timezone": messages.tz_name(),
            "notice": "Only snapshots captured with camera events are listed. Demo and manual images are labelled and are not real CCTV evidence."}


@app.get("/api/events/{eid}/evidence/thumb")
def evidence_thumb(eid: int, db: Session = Depends(get_db), _: str = Depends(require_user)):
    """A small preview of the stored snapshot for the archive gallery (same access rules as the full image)."""
    import cv2
    import numpy as np
    e = db.get(Event, eid)
    if not e or not e.evidence:
        raise HTTPException(404, "No evidence frame stored for this event.")
    im = cv2.imdecode(np.frombuffer(crypto.decrypt(e.evidence), np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        raise HTTPException(404, "The stored snapshot cannot be read.")
    s = min(1.0, 240 / max(im.shape[:2]))
    ok, buf = cv2.imencode(".jpg", cv2.resize(im, (max(1, int(im.shape[1] * s)), max(1, int(im.shape[0] * s)))), [cv2.IMWRITE_JPEG_QUALITY, 70])
    return Response(buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/events/{eid}/evidence")
def evidence(eid: int, download: bool = False, db: Session = Depends(get_db), _: str = Depends(require_user)):
    """The stored camera snapshot of one event. Login required; every view and download is audited (see audit middleware)."""
    e = db.get(Event, eid)
    if not e or not e.evidence:
        raise HTTPException(404, "No evidence frame stored for this event.")
    headers = {"Cache-Control": "no-store", "X-Evidence-Source": e.evidence_source or "unknown",
               "X-Evidence-Camera": e.camera.code, "X-Evidence-Captured-At": (e.evidence_at or e.ts).isoformat() + "Z"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="evidence-event-{e.id}-{e.camera.code}.jpg"'
    return Response(crypto.decrypt(e.evidence), media_type="image/jpeg", headers=headers)


@app.get("/api/stream/events")
async def live_events(request: Request, _: str = Depends(require_user)):
    """Server-Sent Events: new events, alert updates and camera status changes (metadata only)."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=200)

    def push(msg: dict):
        def put():
            if not q.full():
                q.put_nowait(msg)
        loop.call_soon_threadsafe(put)

    unsubscribe = hub.subscribe(push, request.state.org)  # set by require_user from the signed session

    async def gen():
        try:
            yield "retry: 3000\n\n: connected\n\n"
            while not await request.is_disconnected():
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=10)
                    yield f"data: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            unsubscribe()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- notifications (identity-match alerts only)
class RecipientIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: Optional[str] = Field(None, max_length=20)  # E.164, e.g. +15551234567; stored encrypted, never returned
    enabled: bool = True
    branch_ids: list[int] = []


def recipient_d(r: dbm.NotificationRecipient) -> dict:
    return {"id": r.id, "name": r.name, "channel": r.channel, "enabled": r.enabled,
            "destination": notify.mask(crypto.decrypt_text(r.destination_enc)),
            "branch_ids": sorted(service.csv_ids(r.branch_ids)), "created_by": r.created_by,
            "created_at": service.iso(r.created_at)}


def _check_phone(p: Optional[str]) -> str:
    if not p or not notify.valid_phone(p.strip()):
        raise HTTPException(422, "Phone number must be in international format, e.g. +15551234567.")
    return p.strip()


@app.get("/api/notifications/status")
def notification_status(_: str = Depends(require_admin)):
    ok = notify.sms_configured()
    return {"sms_configured": ok, "sms_provider": settings.sms_provider or None,
            "message": "SMS is configured." if ok else
            "SMS delivery is unavailable: no SMS provider is configured. Alerts appear on the dashboard only; no message is sent.",
            "includes_name": settings.notify_include_name, "unknown_face_alerts": settings.unknown_face_alerts}


@app.get("/api/notifications/email/status")
def email_status(_: str = Depends(require_admin)):
    """Whether Gmail alerts are configured and the result of the last test. Never returns the app password or full addresses."""
    return notify.email_status()


@app.post("/api/notifications/email/test")
def email_test(request: Request, actor: str = Depends(require_admin)):
    """Send one real test email. Reports "sent" only if Gmail accepted it; at most one test every 20 seconds."""
    last = notify.last_test.get("ts")
    if last and (utcnow() - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ")).total_seconds() < 20:
        raise HTTPException(429, "A test email was just sent; wait 20 seconds before sending another.")
    res = notify.send_test_email()
    _audit_auth(request, actor, f"email test: {res['status']}")
    return res


@app.get("/api/notifications/recipients")
def list_recipients(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return [recipient_d(r) for r in db.scalars(select(dbm.NotificationRecipient).order_by(dbm.NotificationRecipient.id))]


@app.post("/api/notifications/recipients", status_code=201)
def add_recipient(body: RecipientIn, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
    r = dbm.NotificationRecipient(name=body.name, destination_enc=crypto.encrypt_text(_check_phone(body.phone)),
                                  enabled=body.enabled, created_by=actor,
                                  branch_ids=",".join(str(i) for i in sorted(set(body.branch_ids))))
    db.add(r)
    db.commit()
    return recipient_d(r)


@app.put("/api/notifications/recipients/{rid}")
def update_recipient(rid: int, body: RecipientIn, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    r = db.get(dbm.NotificationRecipient, rid)
    if not r:
        raise HTTPException(404, "Recipient not found.")
    r.name, r.enabled = body.name, body.enabled
    r.branch_ids = ",".join(str(i) for i in sorted(set(body.branch_ids)))
    if body.phone:
        r.destination_enc = crypto.encrypt_text(_check_phone(body.phone))
    db.commit()
    return recipient_d(r)


@app.delete("/api/notifications/recipients/{rid}")
def delete_recipient(rid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    r = db.get(dbm.NotificationRecipient, rid)
    if not r:
        raise HTTPException(404, "Recipient not found.")
    db.delete(r)
    db.commit()
    return {"ok": True}


@app.get("/api/alerts/{aid}/notifications")
def alert_notifications(aid: int, db: Session = Depends(get_db), _: str = Depends(require_user)):
    """What was actually done to tell people about this alert (never contains phone numbers)."""
    if not db.get(Alert, aid):
        raise HTTPException(404, "Alert not found.")
    rows = db.scalars(select(dbm.NotificationLog).where(dbm.NotificationLog.alert_id == aid).order_by(dbm.NotificationLog.id)).all()
    return {"sms_configured": notify.sms_configured(), "email_configured": notify.email_configured(),
            "deliveries": [{"recipient": x.recipient_name, "channel": x.channel, "status": x.status, "detail": x.detail,
                            "ts": service.iso(x.ts)} for x in rows]}


# ---------------------------------------------------------------- dashboard + AI
def _stats(db: Session, branch_id, date_from, date_to) -> dict:
    # Counts use mapped columns (func.count(Model.id)), not select_from(): only those are visible to tenant scoping.
    grouped = filtered_events(branch_id, date_from, date_to).with_only_columns(Event.outcome, func.count(Event.id))
    counts = dict(db.execute(grouped.order_by(None).group_by(Event.outcome)).all())
    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    q = select(func.count(Event.id)).where(Event.ts >= today, Event.outcome != "technical")
    if branch_id:
        q = q.where(Event.observed_branch_id == branch_id)
    pq = select(func.count(Alert.id)).join(Event).where(Alert.status == "pending", Alert.kind == "cross_branch")
    allq = select(func.count(Alert.id)).join(Event).where(Alert.status == "pending")
    if branch_id:
        pq, allq = (x.where(Event.observed_branch_id == branch_id) for x in (pq, allq))
    sq = select(func.count(Student.id)).where(Student.status == "active")
    if branch_id:
        sq = sq.where(Student.branch_id == branch_id)
    return {"counts": counts, "today": db.scalar(q), "pending_cross": db.scalar(pq), "pending_all": db.scalar(allq),
            "students": db.scalar(sq)}


@app.get("/api/dashboard")
def dashboard(branch_id: Optional[int] = None, date_from: Optional[str] = None, date_to: Optional[str] = None,
              db: Session = Depends(get_db), _: str = Depends(require_user)):
    st = _stats(db, branch_id, date_from, date_to)
    cams = [camera_d(c, db) for c in db.scalars(select(Camera).order_by(Camera.id))]
    recent = db.scalars(filtered_events(branch_id, date_from, date_to).order_by(Event.ts.desc()).limit(15)).all()
    cam_status = {}
    for c in cams:
        cam_status[c["display_status"]] = cam_status.get(c["display_status"], 0) + 1
    return {
        "students_enrolled": st["students"],
        "students_with_templates": db.scalar(select(func.count(func.distinct(FaceTemplate.student_id)))),
        "active_branches": db.scalar(select(func.count(Branch.id)).where(Branch.active)),
        "camera_status": cam_status, "camera_states": _count_by(cams, "source_state"), "cameras": len(cams), "events_today": st["today"],
        "pending_cross_branch": st["pending_cross"], "pending_alerts": st["pending_all"],
        "outcome_counts": st["counts"], "recent": [service.event_dict(e, _alert_status(db, e)) for e in recent],
    }


class StatsIn(BaseModel):
    branch_id: Optional[int] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None


def _stats_payload(db, body: StatsIn) -> dict:
    d = dashboard(body.branch_id, body.date_from, body.date_to, db, "")
    b = db.get(Branch, body.branch_id) if body.branch_id else None
    c = d["outcome_counts"]
    districts: dict[str, int] = {}
    for ev in db.scalars(filtered_events(body.branch_id, body.date_from, body.date_to).where(Event.outcome != "technical")):
        districts[ev.camera.district or "unlabelled"] = districts.get(ev.camera.district or "unlabelled", 0) + 1
    return {"districts": districts, "date": f"{body.date_from or 'all'} to {body.date_to or 'now'}", "branch": b.name if b else None,
            "students_enrolled": d["students_enrolled"], "active_branches": d["active_branches"],
            "events_total": sum(c.values()), "normal": c.get("normal", 0), "cross_branch": c.get("cross_branch", 0),
            "unrecognized": c.get("unrecognized", 0), "technical": c.get("technical", 0),
            "pending_alerts": d["pending_alerts"], "cameras": d["camera_status"]}


@app.post("/api/ai/daily-summary")
def ai_daily(body: StatsIn, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return llm.generate("daily_summary", _stats_payload(db, body))


@app.post("/api/ai/report")
def ai_report(body: StatsIn, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return llm.generate("report", _stats_payload(db, body))


class AlertAI(BaseModel):
    mode: Literal["summary", "explain"] = "summary"


@app.post("/api/ai/alerts/{aid}")
def ai_alert(aid: int, body: AlertAI, db: Session = Depends(get_db), _: str = Depends(require_user)):
    a = db.get(Alert, aid)
    if not a:
        raise HTTPException(404, "Alert not found.")
    e = a.event
    payload = {"alert_id": a.id, "kind": a.kind, "status": a.status,
               "student_code": e.student.student_code if e.student else None,
               "registered_branch": e.registered_branch.name if e.registered_branch else None,
               "observed_branch": e.observed_branch.name,
               "camera": f"{e.camera.code} {e.camera.name}" + (f" (configured district: {e.camera.district})" if e.camera.district else ""),
               "timestamp": service.iso(e.ts), "similarity": e.similarity, "threshold": settings.similarity_threshold,
               "reviewer_notes": a.notes}
    return llm.generate("alert_summary" if body.mode == "summary" else "alert_explain", payload)


@app.get("/api/health")
def healthz():
    return {"status": "ok"}


# ---------------------------------------------------------------- frontend (production build)
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        f = (DIST / path).resolve()
        return FileResponse(f if f.is_file() and DIST in f.parents else DIST / "index.html")



















