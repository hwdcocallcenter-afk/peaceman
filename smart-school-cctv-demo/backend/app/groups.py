"""Camera groups and officers (Phase 1A): who is responsible for which cameras. Administrator only. Nothing here sends a message or touches a camera.

Rules (all enforced here AND in the database):
  * ONE CAMERA = ONE GROUP. A camera that already belongs to another group is refused with HTTP 409 naming that group; only an explicit move (move=true) changes it.
    The unique constraint on camera_group_members.camera_id repeats the rule in the database, so even a race or a bug cannot produce a second assignment.
  * A group is never deleted, only deactivated. Cameras are never created, edited or reordered here: only the membership row is written.
  * An officer's mobile number is validated (international format), stored encrypted and shown only masked, in lists, audit entries and logs.
  * An officer may belong to many groups; each assignment has its own permissions. The investigation permissions cannot be switched on until
    settings.investigation_legal_approval is true (it is not: legal approval is a separate decision).
  * An inactive officer, an inactive group or an unassigned permission never yields a recipient (see eligible_recipients).
"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, crypto, notify
from .config import settings
from .db import AuditLog, Camera, CameraGroup, CameraGroupMember, Officer, OfficerAssignment, User, group_name_key, utcnow


def iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def code_key(code: str) -> tuple:
    """CAM-02 before CAM-10: the number in the code, then the text."""
    m = re.search(r"(\d+)(?!.*\d)", code or "")
    return (int(m.group(1)) if m else 10 ** 9, code or "")


def normalize_mobile(p: Optional[str]) -> str:
    """The one form a number is stored and compared in: spaces, dots, dashes and brackets removed, a leading 00 read as +. "+252 61-234 5678" and
    "00252612345678" are the same number. The result is checked against the international format afterwards."""
    s = re.sub(r"[\s.\-()]", "", p or "")
    return "+" + s[2:] if s.startswith("00") else s


def mobile_hash(number: str) -> str:
    """Keyed hash of the normalised number (see crypto.blind_index): unique per organisation in the database, never the number itself."""
    return crypto.blind_index("officer-mobile", number)


def find_group_by_name(db: Session, name: str, skip: Optional[int] = None) -> Optional[CameraGroup]:
    """A group of this organisation with the same name ignoring case and spacing (the session is organisation-scoped)."""
    q = select(CameraGroup).where(CameraGroup.name_key == group_name_key(name))
    if skip is not None:
        q = q.where(CameraGroup.id != skip)
    return db.scalars(q).first()


def find_officer_by_mobile(db: Session, number: str, skip: Optional[int] = None) -> Optional[Officer]:
    """An officer of this organisation with this (normalised) number: by keyed hash, and for rows saved before the hash existed, by decrypting."""
    q = select(Officer).where(or_(Officer.mobile_hash == mobile_hash(number), Officer.mobile_hash.is_(None)))
    for o in db.scalars(q):
        if o.id != skip and (o.mobile_hash is not None or crypto.decrypt_text(o.mobile_enc) == number):
            return o
    return None


def eligible_recipients(db: Session, camera_id: int, kind: str) -> list[dict]:
    """The officers who may be told about this camera, for kind "fault" or "investigation": the camera's group is active, the officer is active and has that permission in
    that group (investigation also needs legal approval). Names and designations only: the number stays encrypted until a sender really needs it. Used by later phases."""
    if kind not in ("fault", "investigation", "recognition"):
        raise ValueError("kind must be 'fault', 'investigation' or 'recognition'")
    if kind == "investigation" and not settings.investigation_legal_approval:
        return []
    m = db.scalar(select(CameraGroupMember).where(CameraGroupMember.camera_id == camera_id))
    if m is None:
        return []
    g = db.get(CameraGroup, m.group_id)
    if g is None or not g.active:
        return []
    flag = {"fault": OfficerAssignment.receive_fault, "investigation": OfficerAssignment.receive_investigation, "recognition": OfficerAssignment.receive_recognition}[kind]
    out = []
    for a, o in db.execute(select(OfficerAssignment, Officer).join(Officer, Officer.id == OfficerAssignment.officer_id)
                           .where(OfficerAssignment.group_id == g.id, flag.is_(True), Officer.active.is_(True)).order_by(Officer.id)):
        out.append({"officer_id": o.id, "name": o.full_name, "designation": o.designation, "group_id": g.id, "leader": bool(a.is_leader)})
    return out


def group_assignments(db: Session, group_id: int) -> list[tuple]:
    """Every (assignment, officer) of one group, active or not, so a routing decision can say exactly why nobody was eligible. Names and designations only."""
    return list(db.execute(select(OfficerAssignment, Officer).join(Officer, Officer.id == OfficerAssignment.officer_id)
                           .where(OfficerAssignment.group_id == group_id).order_by(Officer.id)))


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field("", max_length=300)
    active: bool = True


class MoveIn(BaseModel):
    camera_ids: list[int] = Field(min_length=1, max_length=200)
    move: bool = False  # True = the administrator explicitly moves cameras that belong to another group


class OfficerIn(BaseModel):
    full_name: str = Field(min_length=1, max_length=120)
    designation: str = Field(min_length=1, max_length=120)
    mobile: Optional[str] = Field(None, max_length=20)  # international format; required to create, blank on update keeps the saved one
    active: bool = True
    user_id: Optional[int] = None
    is_senior: Optional[bool] = None   # organisation-level roles; left out (None) = unchanged
    is_it_team: Optional[bool] = None
    sms_consent: Optional[bool] = None  # recorded SMS consent; left out (None) = unchanged. Never assumed: it is false until an administrator records it.


class AssignmentIn(BaseModel):
    receive_fault: bool = False
    receive_investigation: bool = False  # disabled until legal approval
    view_evidence: bool = False          # disabled until legal approval
    # None = leave as it is, so a client that only knows the three fields above never clears these two by saving.
    receive_recognition: Optional[bool] = None  # told of recognition alerts from this group's cameras (not an investigation permission; no legal lock, live delivery is separately off)
    is_leader: Optional[bool] = None            # the group's designated leader: at most one per group


def build_router(require_admin, get_db) -> APIRouter:
    r = APIRouter(tags=["camera-groups-officers"])

    def log(db: Session, request: Request, actor: str, action: str, detail: str = "", code: int = 200) -> None:
        audit.log(db, actor, getattr(request.state, "role", ""), action, code, detail)

    # ------------------------------------------------------------ groups
    def members_of(db: Session, gid: int) -> list[Camera]:
        cams = [db.get(Camera, m.camera_id) for m in db.scalars(select(CameraGroupMember).where(CameraGroupMember.group_id == gid))]
        return sorted([c for c in cams if c is not None], key=lambda c: code_key(c.code))

    def group_d(db: Session, g: CameraGroup) -> dict:
        offs = []
        for a, o in db.execute(select(OfficerAssignment, Officer).join(Officer, Officer.id == OfficerAssignment.officer_id)
                               .where(OfficerAssignment.group_id == g.id).order_by(Officer.full_name)):
            offs.append({"officer_id": o.id, "full_name": o.full_name, "designation": o.designation, "officer_active": o.active, "receive_recognition": a.receive_recognition, "is_leader": a.is_leader, "receive_fault": a.receive_fault,
                         "receive_investigation": a.receive_investigation, "view_evidence": a.view_evidence})
        return {"id": g.id, "name": g.name, "description": g.description, "active": g.active, "created_by": g.created_by, "created_at": iso(g.created_at),
                "updated_by": g.updated_by, "updated_at": iso(g.updated_at),
                "cameras": [{"id": c.id, "code": c.code, "name": c.name, "source_type": c.source_type, "status": c.status} for c in members_of(db, g.id)], "officers": offs}

    def get_group(db: Session, gid: int) -> CameraGroup:
        g = db.get(CameraGroup, gid)
        if g is None:
            raise HTTPException(404, "Camera group not found.")
        return g

    @r.get("/api/camera-groups")
    def list_groups(db: Session = Depends(get_db), _: str = Depends(require_admin)):
        return [group_d(db, g) for g in db.scalars(select(CameraGroup).order_by(CameraGroup.name))]

    @r.get("/api/camera-groups/unassigned")
    def unassigned(db: Session = Depends(get_db), _: str = Depends(require_admin)):
        """Cameras that belong to no group yet (never guessed: an administrator assigns them)."""
        taken = set(db.scalars(select(CameraGroupMember.camera_id)))
        cams = sorted((c for c in db.scalars(select(Camera)) if c.id not in taken), key=lambda c: code_key(c.code))
        return [{"id": c.id, "code": c.code, "name": c.name, "source_type": c.source_type, "status": c.status} for c in cams]

    @r.post("/api/camera-groups", status_code=201)
    def create_group(body: GroupIn, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        name = " ".join(body.name.split())
        if not name:
            raise HTTPException(422, "Give the group a name.")
        if (other := find_group_by_name(db, name)):
            raise HTTPException(409, f'A camera group named "{other.name}" already exists.')
        g = CameraGroup(name=name, description=" ".join(body.description.split()), active=body.active, created_by=actor)
        db.add(g)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, f'A camera group named "{name}" already exists.')
        log(db, request, actor, f"camera group #{g.id} created", f"name={g.name}; active={g.active}")
        return group_d(db, g)

    @r.get("/api/camera-groups/{gid}")
    def one_group(gid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        return group_d(db, get_group(db, gid))

    @r.put("/api/camera-groups/{gid}")
    def edit_group(gid: int, body: GroupIn, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        g = get_group(db, gid)
        name = " ".join(body.name.split())
        if not name:
            raise HTTPException(422, "Give the group a name.")
        if (other := find_group_by_name(db, name, skip=g.id)):
            raise HTTPException(409, f'A camera group named "{other.name}" already exists.')
        desc = " ".join(body.description.split())
        changes = []
        if g.name != name:
            changes.append(f"name: {g.name!r} -> {name!r}")
        if g.description != desc:
            changes.append("description changed")
        if g.active != body.active:
            changes.append(f"active: {g.active} -> {body.active}")
        g.name, g.description, g.active, g.updated_by, g.updated_at = name, desc, body.active, actor, utcnow()
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, f'A camera group named "{name}" already exists.')
        label = "deactivated" if changes == ["active: True -> False"] else "reactivated" if changes == ["active: False -> True"] else "updated"
        log(db, request, actor, f"camera group #{g.id} {label}", "; ".join(changes) or "no change")
        return group_d(db, g)

    @r.get("/api/camera-groups/{gid}/history")
    def group_history(gid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        """Who changed this group and when, newest first, from the audit trail: creation, edits, (de)activation, cameras assigned, removed and moved in or
        out, officers assigned or removed. The audit trail is organisation-scoped like everything else."""
        get_group(db, gid)
        rows = db.scalars(select(AuditLog).where(or_(
            AuditLog.action.like(f"camera group #{gid} %"),          # created / updated / deactivated / reactivated
            AuditLog.action.like(f"camera % to group #{gid}"),       # camera assigned or moved INTO this group
            AuditLog.action.like(f"% removed from group #{gid}"),    # camera or officer removed
            AuditLog.detail.like(f'from group #{gid} "%'),           # camera moved OUT of this group
            AuditLog.action.like(f"officer #% assignment to group #{gid} set"),
        )).order_by(AuditLog.id.desc()).limit(300)).all()
        return [{"ts": iso(x.ts), "actor": x.actor, "action": x.action, "detail": x.detail} for x in rows]

    def conflicts_for(db: Session, gid: int, cams: list[Camera]) -> list[dict]:
        out = []
        for c in cams:
            m = db.scalar(select(CameraGroupMember).where(CameraGroupMember.camera_id == c.id))
            if m is not None and m.group_id != gid:
                other = db.get(CameraGroup, m.group_id)
                out.append({"camera_id": c.id, "camera_code": c.code, "current_group_id": m.group_id, "current_group_name": other.name if other else ""})
        return out

    def conflict_response(conflicts: list[dict]) -> JSONResponse:
        names = "; ".join(f'{c["camera_code"]} is already in "{c["current_group_name"]}"' for c in conflicts)
        return JSONResponse(status_code=409, content={"detail": f"A camera can belong to one group only. {names}. Move it explicitly if that is intended.", "conflicts": conflicts})

    @r.post("/api/camera-groups/{gid}/cameras")
    def assign_cameras(gid: int, body: MoveIn, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        """Assign cameras to this group. All or nothing: if any camera belongs to another group the request is refused (409, naming each current group) unless move=true."""
        g = get_group(db, gid)
        if not g.active:
            raise HTTPException(409, "This camera group is deactivated; reactivate it before assigning cameras.")
        ids = list(dict.fromkeys(body.camera_ids))
        cams = [db.get(Camera, i) for i in ids]
        missing = [i for i, c in zip(ids, cams) if c is None]
        if missing:
            raise HTTPException(404, f"Camera not found: {', '.join(str(i) for i in missing)}.")
        conflicts = conflicts_for(db, gid, cams)
        if conflicts and not body.move:
            return conflict_response(conflicts)
        moved_from = {c["camera_id"]: c for c in conflicts}
        done = []
        for c in cams:
            m = db.scalar(select(CameraGroupMember).where(CameraGroupMember.camera_id == c.id))
            if m is not None and m.group_id == gid:
                continue  # already in this group: nothing to do
            if m is not None:
                m.group_id, m.assigned_by, m.assigned_at = gid, actor, utcnow()
            else:
                db.add(CameraGroupMember(group_id=gid, camera_id=c.id, assigned_by=actor))
            done.append(c)
        try:
            db.commit()
        except IntegrityError:  # another request assigned one of these cameras at the same moment: the database refused it
            db.rollback()
            return conflict_response(conflicts_for(db, gid, cams) or [{"camera_id": 0, "camera_code": "a camera", "current_group_id": 0, "current_group_name": "another group"}])
        for c in done:
            f = moved_from.get(c.id)
            if f:
                log(db, request, actor, f"camera {c.code} moved to group #{gid}", f'from group #{f["current_group_id"]} "{f["current_group_name"]}" to "{g.name}" (explicit move)')
            else:
                log(db, request, actor, f"camera {c.code} assigned to group #{gid}", f'group "{g.name}"')
        return group_d(db, g)

    @r.delete("/api/camera-groups/{gid}/cameras/{cid}")
    def remove_camera(gid: int, cid: int, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        g = get_group(db, gid)
        m = db.scalar(select(CameraGroupMember).where(CameraGroupMember.camera_id == cid, CameraGroupMember.group_id == gid))
        cam = db.get(Camera, cid)
        if m is None or cam is None:
            raise HTTPException(404, "That camera is not in this group.")
        db.delete(m)
        db.commit()
        log(db, request, actor, f"camera {cam.code} removed from group #{gid}", f'group "{g.name}"')
        return group_d(db, g)

    # ------------------------------------------------------------ officers
    def user_d(db: Session, uid: Optional[int]) -> Optional[dict]:
        u = db.get(User, uid) if uid else None
        return {"id": u.id, "email": u.email} if u else None

    def officer_d(db: Session, o: Officer) -> dict:
        asg = []
        for a, g in db.execute(select(OfficerAssignment, CameraGroup).join(CameraGroup, CameraGroup.id == OfficerAssignment.group_id)
                               .where(OfficerAssignment.officer_id == o.id).order_by(CameraGroup.name)):
            asg.append({"group_id": g.id, "group_name": g.name, "group_active": g.active, "receive_recognition": a.receive_recognition, "is_leader": a.is_leader, "receive_fault": a.receive_fault,
                        "receive_investigation": a.receive_investigation, "view_evidence": a.view_evidence})
        return {"id": o.id, "full_name": o.full_name, "designation": o.designation, "mobile": notify.mask(crypto.decrypt_text(o.mobile_enc)), "active": o.active,
                "is_senior": bool(o.is_senior), "is_it_team": bool(o.is_it_team), "sms_consent": bool(o.sms_consent),
                "sms_consent_at": iso(o.sms_consent_at), "sms_consent_by": o.sms_consent_by,
                "user": user_d(db, o.user_id), "assignments": asg, "created_by": o.created_by, "created_at": iso(o.created_at),
                "updated_by": o.updated_by, "updated_at": iso(o.updated_at)}

    def get_officer(db: Session, oid: int) -> Officer:
        o = db.get(Officer, oid)
        if o is None:
            raise HTTPException(404, "Officer not found.")
        return o

    def check_mobile(p: Optional[str]) -> str:
        number = normalize_mobile(p)
        if not notify.valid_phone(number):
            raise HTTPException(422, "The mobile number must be in international format, for example +252612345678.")
        return number

    def integrity_409(db: Session, number: Optional[str], skip: Optional[int] = None) -> HTTPException:
        """The database refused the row (another request saved the same number or user link at the same moment): say which."""
        if number and (dup := find_officer_by_mobile(db, number, skip=skip)):
            return HTTPException(409, f"That mobile number already belongs to officer {dup.full_name}.")
        return HTTPException(409, "That system user is already linked to another officer.")

    def check_user(db: Session, uid: Optional[int], skip: Optional[int] = None) -> None:
        if uid is None:
            return
        org = db.info.get("org_id")
        u = db.get(User, uid)
        if u is None or u.organization_id != org:
            raise HTTPException(404, "That system user does not exist.")
        taken = db.scalars(select(Officer).where(Officer.user_id == uid)).first()
        if taken is not None and taken.id != skip:
            raise HTTPException(409, f"That system user is already linked to officer {taken.full_name}.")

    @r.get("/api/officers")
    def list_officers(db: Session = Depends(get_db), _: str = Depends(require_admin)):
        return [officer_d(db, o) for o in db.scalars(select(Officer).order_by(Officer.full_name, Officer.id))]

    @r.get("/api/officers/users")
    def linkable_users(db: Session = Depends(get_db), _: str = Depends(require_admin)):
        """System users of this organisation that an officer may be linked to (email only)."""
        org = db.info.get("org_id")
        return [{"id": u.id, "email": u.email} for u in db.scalars(select(User).where(User.organization_id == org).order_by(User.email))]

    @r.post("/api/officers", status_code=201)
    def create_officer(body: OfficerIn, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        number = check_mobile(body.mobile)
        if (dup := find_officer_by_mobile(db, number)):
            raise HTTPException(409, f"That mobile number already belongs to officer {dup.full_name}.")
        check_user(db, body.user_id)
        o = Officer(full_name=" ".join(body.full_name.split()), designation=" ".join(body.designation.split()), mobile_enc=crypto.encrypt_text(number),
                    mobile_hash=mobile_hash(number), active=body.active, user_id=body.user_id, created_by=actor,
                    is_senior=bool(body.is_senior), is_it_team=bool(body.is_it_team))
        if body.sms_consent:
            o.sms_consent, o.sms_consent_at, o.sms_consent_by = True, utcnow(), actor
        db.add(o)
        try:
            db.commit()
        except IntegrityError:  # a simultaneous request saved the same number (or user link) first: the database's unique constraint refused this one
            db.rollback()
            raise integrity_409(db, number)
        log(db, request, actor, f"officer #{o.id} created", f"name={o.full_name}; designation={o.designation}; mobile={notify.mask(number)}; active={o.active}; user_link={o.user_id}; senior={o.is_senior}; it_team={o.is_it_team}; sms_consent={o.sms_consent}")
        return officer_d(db, o)

    @r.get("/api/officers/{oid}")
    def one_officer(oid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        return officer_d(db, get_officer(db, oid))

    @r.put("/api/officers/{oid}")
    def edit_officer(oid: int, body: OfficerIn, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        o = get_officer(db, oid)
        changes = []
        name, desig = " ".join(body.full_name.split()), " ".join(body.designation.split())
        if o.full_name != name:
            changes.append(f"name: {o.full_name!r} -> {name!r}")
        if o.designation != desig:
            changes.append(f"designation: {o.designation!r} -> {desig!r}")
        number = None
        if body.mobile and body.mobile.strip():
            number = check_mobile(body.mobile)
            if number != crypto.decrypt_text(o.mobile_enc):
                if (dup := find_officer_by_mobile(db, number, skip=o.id)):
                    raise HTTPException(409, f"That mobile number already belongs to officer {dup.full_name}.")
                changes.append(f"mobile: changed to {notify.mask(number)}")
                o.mobile_enc = crypto.encrypt_text(number)
        if o.mobile_hash is None or number is not None:  # a row saved before the hash existed gets it now
            o.mobile_hash = mobile_hash(number or crypto.decrypt_text(o.mobile_enc))
        if o.active != body.active:
            changes.append(f"active: {o.active} -> {body.active}")
        for field, label in (("is_senior", "Senior Officer role"), ("is_it_team", "IT Team role")):
            want = getattr(body, field)
            if want is not None and bool(getattr(o, field)) != want:
                changes.append(f"{label}: {bool(getattr(o, field))} -> {want}")
                setattr(o, field, want)
        if body.sms_consent is not None and bool(o.sms_consent) != body.sms_consent:
            if body.sms_consent:
                o.sms_consent, o.sms_consent_at, o.sms_consent_by = True, utcnow(), actor
                changes.append("SMS consent recorded")
            else:
                o.sms_consent, o.sms_consent_at, o.sms_consent_by = False, None, None
                changes.append("SMS consent withdrawn")
        if o.user_id != body.user_id:
            check_user(db, body.user_id, skip=o.id)
            changes.append(f"user link: {o.user_id} -> {body.user_id}")
        o.full_name, o.designation, o.active, o.user_id, o.updated_by, o.updated_at = name, desig, body.active, body.user_id, actor, utcnow()
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise integrity_409(db, number, skip=oid)
        label = "deactivated" if changes == ["active: True -> False"] else "reactivated" if changes == ["active: False -> True"] else "updated"
        log(db, request, actor, f"officer #{o.id} {label}", "; ".join(changes) or "no change")
        return officer_d(db, o)

    @r.get("/api/officers/{oid}/history")
    def officer_history(oid: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
        """Who created or changed this officer and their assignments, newest first (from the audit trail; numbers appear masked only)."""
        get_officer(db, oid)
        rows = db.scalars(select(AuditLog).where(AuditLog.action.like(f"officer #{oid} %")).order_by(AuditLog.id.desc()).limit(200)).all()
        return [{"ts": iso(x.ts), "actor": x.actor, "action": x.action, "detail": x.detail} for x in rows]

    @r.put("/api/officers/{oid}/assignments/{gid}")
    def set_assignment(oid: int, gid: int, body: AssignmentIn, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        o, g = get_officer(db, oid), get_group(db, gid)
        if (body.receive_investigation or body.view_evidence) and not settings.investigation_legal_approval:
            raise HTTPException(409, "Investigation notifications and evidence access are disabled until legal approval. Only camera-fault notifications can be assigned now.")
        a = db.scalar(select(OfficerAssignment).where(OfficerAssignment.officer_id == oid, OfficerAssignment.group_id == gid))
        if a is None:
            if not g.active:
                raise HTTPException(409, "This camera group is deactivated; reactivate it before assigning officers.")
            a = OfficerAssignment(officer_id=oid, group_id=gid, assigned_by=actor)
            db.add(a)
        else:
            a.updated_by, a.updated_at = actor, utcnow()
        a.receive_fault, a.receive_investigation, a.view_evidence = body.receive_fault, body.receive_investigation, body.view_evidence
        if body.receive_recognition is not None:
            a.receive_recognition = body.receive_recognition
        if body.is_leader is not None:
            if body.is_leader:
                other = db.execute(select(Officer).join(OfficerAssignment, OfficerAssignment.officer_id == Officer.id)
                                   .where(OfficerAssignment.group_id == gid, OfficerAssignment.is_leader.is_(True), OfficerAssignment.officer_id != oid)).scalars().first()
                if other is not None:
                    db.rollback()
                    raise HTTPException(409, f'Group "{g.name}" already has a leader ({other.full_name}). Remove their leader mark first: a group has one leader.')
                if not o.active:
                    db.rollback()
                    raise HTTPException(409, "An inactive officer cannot be a group leader.")
            a.is_leader = body.is_leader
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "This officer is already assigned to this group.")
        log(db, request, actor, f"officer #{oid} assignment to group #{gid} set", f'group "{g.name}"; fault={a.receive_fault}; recognition={a.receive_recognition}; leader={a.is_leader}; investigation={a.receive_investigation}; evidence={a.view_evidence}')
        return officer_d(db, o)

    @r.delete("/api/officers/{oid}/assignments/{gid}")
    def remove_assignment(oid: int, gid: int, request: Request, db: Session = Depends(get_db), actor: str = Depends(require_admin)):
        o = get_officer(db, oid)
        a = db.scalar(select(OfficerAssignment).where(OfficerAssignment.officer_id == oid, OfficerAssignment.group_id == gid))
        if a is None:
            raise HTTPException(404, "This officer is not assigned to that group.")
        db.delete(a)
        db.commit()
        log(db, request, actor, f"officer #{oid} removed from group #{gid}")
        return officer_d(db, o)

    return r
