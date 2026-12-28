"""Recognition workflow: decode -> analyse faces -> match -> authorisation/rules -> dedupe -> event/alert -> push.

Frames are processed in memory. They are only retained (encrypted) when EVIDENCE_FRAMES_ENABLED is true.
"""
import threading
import time
from datetime import timedelta
from typing import Optional

import cv2
from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

import logging

from . import crypto, face, facetrack, hub, messages, notify
from .config import settings
from .db import DEFAULT_DISTRICTS, Alert, Camera, Event, FaceTemplate, ReferencePhoto, Student, WatchRule, utcnow


log = logging.getLogger("recognition")


def iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def csv_ids(s: Optional[str]) -> set[int]:
    return {int(x) for x in (s or "").split(",") if x.strip().isdigit()}


def monitoring_state(st: Student, now=None) -> str:
    """Why a registry record is (not) eligible for matching."""
    now = now or utcnow()
    if st.status != "active":
        return "Disabled"
    if st.consent_status == "withdrawn":
        return "Consent withdrawn"
    if st.consent_status != "granted":
        return "Consent required"
    if st.review_status == "pending":
        return "Review pending"
    if st.review_status != "approved":
        return "Rejected"
    if st.valid_from and st.valid_from > now:
        return "Not yet valid"
    if st.expires_at and st.expires_at <= now:
        return "Expired"
    return "Active"


def event_dict(e: Event, alert_status: Optional[str] = None) -> dict:
    """alert_status (if known) decides the wording: pending / confirmed / rejected. Without it the event reads as a candidate."""
    return {
        "message": messages.build(e, alert_status), "match_status": messages.match_status(e, alert_status),
        "evidence_info": messages.evidence_info(e),
        "id": e.id, "ts": iso(e.ts), "outcome": e.outcome, "similarity": e.similarity,
        "rule_name": e.rule_name, "priority": e.priority, "has_evidence": e.evidence is not None,
        "severity": notify.severity("recognition" if e.outcome == "normal" else e.outcome, e.priority),
        "camera": {"id": e.camera.id, "code": e.camera.code, "name": e.camera.name, "district": e.camera.district,
                   "district_verified": district_verified(e.camera)},
        "observed_branch": {"id": e.observed_branch.id, "name": e.observed_branch.name},
        "student": {"id": e.student.id, "student_code": e.student.student_code, "full_name": e.student.full_name,
                    "registered_district": e.student.registered_district,
                    "registered_at": iso(e.student.created_at)}  # when the PERSON was registered; never the detection time
        if e.student else None,
        "registered_branch": {"id": e.registered_branch.id, "name": e.registered_branch.name}
        if e.registered_branch else None,
        "input_source": e.input_source, "detail": e.detail,
    }


def alert_dict(a: Alert) -> dict:
    return {"id": a.id, "kind": a.kind, "status": a.status, "reviewer": a.reviewer, "notes": a.notes,
            "reviewed_at": iso(a.reviewed_at), "created_at": iso(a.created_at), "event": event_dict(a.event, a.status)}


def _evidence(img) -> tuple[Optional[bytes], Optional[str]]:
    """Snapshot of THE camera frame that produced the event (encrypted), or (None, why not). One per event, never per frame."""
    if not settings.evidence_enabled:
        return None, "disabled"
    try:
        h, w = img.shape[:2]
        s = min(1.0, 640 / max(h, w))
        small = cv2.resize(img, (int(w * s), int(h * s))) if s < 1 else img
        ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            return crypto.encrypt(buf.tobytes()), None
    except Exception:  # noqa: BLE001 - never log image data
        pass
    return None, "capture_failed"


def _evidence_source(cam: Camera, input_source: str) -> str:
    """live = a real camera frame; demo = simulated/prerecorded footage; manual = an image someone submitted by hand."""
    if input_source != "live":
        return "manual"
    return "demo" if cam.source_type in ("simulated", "video_file") else "live"


def image_format(data: bytes) -> Optional[str]:
    """Identify by file signature (not by client-supplied name/type). Only JPEG, PNG and WebP are accepted."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


# ---------------------------------------------------------------- presence tracking
# In-memory only (no biometric data is persisted by it). A "track" is one person (or one unknown face, matched by
# embedding similarity) continuously in view of one camera at one site with one outcome.
_clock = time.monotonic
_tracks: list[dict] = []
_tlock = threading.Lock()
UNKNOWN_TRACK_SIM = 0.5
UNKNOWN_UNCERTAIN_LOW = 0.35  # similar to an earlier unidentified face, but not enough to say it is the same one
_pending: dict[tuple[int, int], dict] = {}  # (camera, person) -> consecutive-frame streak before a match is confirmed


def reset_tracks() -> None:
    with _tlock:
        _tracks.clear()
        _pending.clear()
    facetrack.reset()


def _bump_pending(cam_id: int, sid: int) -> int:
    """Count this person's consecutive matched frames at this camera. A gap longer than the presence gap restarts the count."""
    now = _clock()
    with _tlock:
        p = _pending.get((cam_id, sid))
        if p is None or now - p["last"] >= settings.presence_gap_seconds:
            p = {"n": 0, "last": now}
        p["n"] += 1
        p["last"] = now
        _pending[(cam_id, sid)] = p
        return p["n"]


def _drop_pending(cam_id: int, sid: Optional[int] = None, keep: Optional[int] = None) -> None:
    """Forget streaks at a camera: one person, or everybody except `keep` (a different face broke the streak)."""
    with _tlock:
        for key in [k for k in _pending if k[0] == cam_id and (sid is None or k[1] == sid) and k[1] != keep]:
            _pending.pop(key, None)


def _unknown_assoc_uncertain(cam: Camera, vec) -> bool:
    """True when an unidentified face resembles an earlier one only weakly: tracking cannot say it is the same face."""
    with _tlock:
        best = max((face.cosine(vec, t["vec"]) for t in _tracks if t["sid"] is None and t["cam"] == cam.id
                    and t["branch"] == cam.branch_id and t["vec"] is not None), default=0.0)
    return UNKNOWN_UNCERTAIN_LOW <= best < UNKNOWN_TRACK_SIM


def _find_track(cam: Camera, student_id: Optional[int], outcome: str, vec) -> Optional[dict]:
    for t in _tracks:
        if (t["cam"], t["branch"], t["sid"], t["outcome"]) != (cam.id, cam.branch_id, student_id, outcome):
            continue
        if student_id is None and not (vec is not None and t["vec"] is not None and face.cosine(vec, t["vec"]) >= UNKNOWN_TRACK_SIM):
            continue
        return t
    return None


def _visit_state(cam: Camera, student_id: Optional[int], outcome: str, vec) -> tuple[str, Optional[dict]]:
    """('same', track): still in view -> suppress. ('returned', track): left and came back -> new alert.
    ('new', None): not tracked yet."""
    now = _clock()
    with _tlock:
        _tracks[:] = [t for t in _tracks if now - t["last"] < max(settings.presence_gap_seconds * 20, 600)]
        t = _find_track(cam, student_id, outcome, vec)
        if t is None:
            return "new", None
        if now - t["last"] < settings.presence_gap_seconds:
            t["last"] = now
            return "same", t
        return "returned", t


def _remember(cam: Camera, student_id: Optional[int], outcome: str, vec, event_id: int) -> None:
    now = _clock()
    with _tlock:
        t = _find_track(cam, student_id, outcome, vec)
        if t is None:
            t = {"cam": cam.id, "branch": cam.branch_id, "sid": student_id, "outcome": outcome, "vec": None}
            _tracks.append(t)
        t.update(last=now, event_id=event_id, vec=vec if student_id is None else None)


def _record(db: Session, cam: Camera, outcome: str, *, student: Optional[Student] = None,
            similarity: Optional[float] = None, input_source: str, detail: str, make_alert: Optional[bool] = None,
            rule_name: Optional[str] = None, priority: str = "normal", evidence: Optional[bytes] = None,
            evidence_reason: Optional[str] = None, bypass_cooldown: bool = False) -> dict:
    """Store an event unless an equivalent one is inside the cooldown window; push new ones live."""
    since = utcnow() - timedelta(seconds=settings.cooldown_seconds)
    q = select(Event).where(Event.camera_id == cam.id, Event.outcome == outcome, Event.ts >= since)
    q = q.where(Event.student_id == student.id) if student else q.where(Event.student_id.is_(None))
    dup = None if bypass_cooldown else db.scalars(q.order_by(Event.ts.desc())).first()
    if dup and settings.cooldown_seconds > 0:
        return {"deduplicated": True, "event": event_dict(dup),
                "message": f"Duplicate within {int(settings.cooldown_seconds)}s cooldown; no new record created."}
    ev = Event(camera_id=cam.id, observed_branch_id=cam.branch_id, student_id=student.id if student else None,
               registered_branch_id=student.branch_id if student else None, outcome=outcome,
               similarity=similarity, input_source=input_source, detail=detail, rule_name=rule_name,
               priority=priority, evidence=evidence, evidence_at=utcnow() if evidence else None,
               evidence_source=_evidence_source(cam, input_source) if evidence else None,
               evidence_reason=None if evidence else evidence_reason)
    db.add(ev)
    db.flush()
    if make_alert is None:
        make_alert = outcome in ("normal", "cross_branch", "unrecognized", "rule_match")
    alert = Alert(event_id=ev.id, kind="recognition" if outcome == "normal" else outcome) if make_alert else None
    if alert:
        db.add(alert)
    db.commit()
    out = {"deduplicated": False, "event": event_dict(ev), "alert_id": alert.id if alert else None}
    demo = input_source == "live" and cam.source_type in ("simulated", "video_file")  # demo footage never reaches a real mailbox or phone
    if alert and alert.kind in notify.IDENTITY_KINDS and student is not None and not demo:
        notify.dispatch_async(alert.id, ev.organization_id)  # configured, authorised recipients only; never for unknown faces
    if alert:
        from . import alert_router  # imported here: alert_router uses groups and outbox, which must not be loaded while service is being imported
        alert_router.route_safely(alert.id, ev.organization_id)  # who is responsible (or why nobody): one record per alert; dry run / off only, sends nothing
    hub.publish({"type": "event", "event": out["event"], "alert_id": out["alert_id"]}, ev.organization_id)
    return out


def technical(db: Session, cam: Camera, detail: str, input_source: str = "live", bypass_cooldown: bool = False) -> dict:
    return {"outcome": "technical", **_record(db, cam, "technical", input_source=input_source, detail=detail,
                                              bypass_cooldown=bypass_cooldown)}


# ---------------------------------------------------------------- templates
def load_vec(blob: bytes):
    try:
        return face.from_bytes(crypto.decrypt(blob))
    except InvalidToken:
        if len(blob) == 512:  # legacy plaintext float32[128] from V1
            return face.from_bytes(blob)
        raise


def migrate_templates(db: Session) -> int:
    """Encrypt any V1 plaintext templates in place."""
    n = 0
    for t in db.scalars(select(FaceTemplate)).all():
        if len(t.embedding) == 512:
            t.embedding = crypto.encrypt(t.embedding)
            n += 1
    if n:
        db.commit()
    return n


def _eligibility(db: Session, cam: Camera) -> tuple[list[tuple[int, object]], dict]:
    """Templates of every eligible enrolled person IN THIS CAMERA'S ORGANISATION, whatever site the camera is at. A match at another site
    is reported as a cross-site warning by _evaluate (never a silent normal match) and still needs a person to review it.

    The explanation holds counts and reason labels only: no names, IDs, photos or embeddings. The session must be bound to the camera's
    organisation: a system-scope session would read every organisation's people (see live.Worker._process)."""
    now = utcnow()
    out: list = []
    skipped: dict[str, int] = {}
    enrolled = 0
    for st in db.scalars(select(Student)):
        if not st.templates:
            continue
        enrolled += len(st.templates)
        reason = monitoring_state(st, now)
        if reason != "Active":
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        out.extend((st.id, load_vec(t.embedding)) for t in st.templates)
    return out, {"enrolled_templates": enrolled, "eligible_templates": len(out), "skipped_records": skipped}


def _eligible_templates(db: Session, cam: Camera) -> list[tuple[int, object]]:
    """Templates of persons whose record is approved, enabled and in date (any site; see _eligibility)."""
    now = utcnow()
    out = []
    for st in db.scalars(select(Student).where(Student.status == "active")):
        if monitoring_state(st, now) != "Active":
            continue
        out.extend((st.id, load_vec(t.embedding)) for t in st.templates)
    return out


# ---------------------------------------------------------------- rules
def _rule_active(r: WatchRule, cam: Camera, now) -> bool:
    return (r.enabled and (not r.starts_at or r.starts_at <= now) and (not r.expires_at or r.expires_at > now)
            and (r.camera_id is None or r.camera_id == cam.id))


def _evaluate(st: Student, cam: Camera) -> dict:
    """Decide outcome/alert for a provisional match. No rules configured => default cross-site check."""
    now, same = utcnow(), st.branch_id == cam.branch_id
    rules = [r for r in st.rules if _rule_active(r, cam, now)]
    if not st.rules:
        if same:
            return dict(outcome="normal", make_alert=True, detail="Registered person recognised at their registered site (provisional match).")
        return dict(outcome="cross_branch", make_alert=True, rule_name="Default cross-site check", priority="normal",
                    detail=f"Provisional match: registered at {st.branch.name}, observed at {cam.branch.name}. Review required.")
    for r in sorted(rules, key=lambda r: r.priority != "high"):
        if r.kind == "cross_site" and not same and cam.branch_id not in csv_ids(r.exempt_branch_ids):
            return dict(outcome="cross_branch", make_alert=True, rule_name=r.name, priority=r.priority,
                        detail=f"Rule '{r.name}': registered at {st.branch.name}, observed at {cam.branch.name}.")
        if r.kind == "watch_site" and (r.branch_id is None or r.branch_id == cam.branch_id):
            return dict(outcome="rule_match", make_alert=True, rule_name=r.name, priority=r.priority,
                        detail=f"Rule '{r.name}' applies at {cam.branch.name}. Provisional match; review required.")
    return dict(outcome="normal", make_alert=True,
                detail="Registered person recognised; no security rule triggered (provisional match)." if same else
                f"Registered person recognised at {cam.branch.name} (registered at {st.branch.name}); no security rule triggered (provisional match).")


_diag_last: dict[int, float] = {}


def _diag_due(cam: Camera) -> bool:
    """Would a diagnostics line be written for this camera now? (At most one every 5 s.) The probe that explains a frame without a face is
    several times more expensive than the analysis itself, and for live frames its only use is that log line."""
    return settings.recognition_diagnostics and _clock() - _diag_last.get(cam.id, -1e9) >= 5


def _diag_log(cam: Camera, outcome: str, **facts) -> None:
    """Safe diagnostics (counts, reasons, similarity scores). Never names, IDs, photos, embeddings or keys.
    At most one line per camera every 5 s so a live feed does not flood the log."""
    if not settings.recognition_diagnostics:
        return
    now = _clock()
    if now - _diag_last.get(cam.id, -1e9) < 5:
        return
    _diag_last[cam.id] = now
    log.info("recognition camera=%s outcome=%s %s", cam.id, outcome,
             " ".join(f"{k}={round(v, 3) if isinstance(v, float) else v}" for k, v in facts.items()))


def _decide(db, cam, a: face.FaceAnalysis, templates, input_source, evidence, ft: Optional[facetrack.Track] = None) -> dict:
    # The approved threshold and margin decide every single frame, exactly as before; tracking only COMBINES such decisions.
    m = face.match(a.feature, [(sid, v) for sid, v in templates], settings.similarity_threshold, settings.match_margin)
    st, ev, vec = None, None, a.feature  # unknown faces are tracked by embedding similarity (memory only)
    if m.student_id is None:
        outcome = "unrecognized"
    else:
        st = db.get(Student, m.student_id)
        ev = _evaluate(st, cam)
        outcome, vec = ev.pop("outcome"), None
    sid = st.id if st else None
    best = round(m.best_score, 3) if templates else None
    n = facetrack.vote(ft, sid, m.best_score) if ft is not None else 0  # agreeing frames for this person in THIS face's track
    state, track = _visit_state(cam, sid, outcome, vec)
    if state == "same":  # person still in view: same visit, no new event
        existing = db.get(Event, track["event_id"])
        if existing:
            if ft is not None and sid is not None:
                facetrack.confirm(ft, sid)
            return {"outcome": outcome, "threshold": settings.similarity_threshold, "deduplicated": True,
                    "event": event_dict(existing), "best_similarity": best, "_sid": sid,
                    "message": "Person still in view (same visit); no new event created."}
    if st is not None and state in ("new", "returned") and input_source == "live" and settings.match_confirm_frames > 1:
        if ft is None:
            n = _bump_pending(cam.id, sid)  # no face position available: fall back to the per-person count
        if n < settings.match_confirm_frames:  # seen, but not yet in enough agreeing frames: claim nothing
            return {"outcome": "pending", "pending": True, "deduplicated": False, "event": None, "_sid": sid,
                    "threshold": settings.similarity_threshold, "best_similarity": best,
                    "tracking": {"frames_matched": n, "frames_needed": settings.match_confirm_frames, "certain": False},
                    "message": f"Possible match in {n} of {settings.match_confirm_frames} frames of this face; waiting for "
                               "confirmation. No identity is claimed yet and no alert is raised."}
        _drop_pending(cam.id, sid)
    if ft is not None and sid is not None:
        facetrack.confirm(ft, sid)
    bypass = state == "returned"  # left and came back: a new alert even inside the cooldown
    if st is None:
        # Not a reliable match: kept as a minimal operational record only. No similarity, no evidence frame, no alert
        # (unless an administrator enables UNKNOWN_FACE_ALERTS), never labelled suspicious.
        if m.ambiguous:
            why = "More than one registered person was similar"
        elif not templates:  # nobody was compared: say so, instead of blaming the face
            why = "No eligible enrolled person to compare against (see the skipped-records count)"
        else:
            why = "No registered person matched reliably"
        weak = " It could not be reliably associated with an earlier unidentified face, so it is recorded separately." \
            if state != "same" and _unknown_assoc_uncertain(cam, vec) else ""
        r = _record(db, cam, "unrecognized", similarity=None, input_source=input_source,
                    detail=f"{why}; the face was not identified.{weak}", bypass_cooldown=bypass,
                    evidence=evidence[0] if settings.evidence_unknown_faces else None,
                    evidence_reason=evidence[1] if settings.evidence_unknown_faces else "unknown_face",
                    make_alert=settings.unknown_face_alerts)
    else:
        r = _record(db, cam, outcome, student=st, similarity=round(m.best_score, 4), input_source=input_source,
                    evidence=evidence[0], evidence_reason=evidence[1], bypass_cooldown=bypass, **ev)
    _remember(cam, sid, outcome, vec, r["event"]["id"])
    return {"outcome": r["event"]["outcome"], "threshold": settings.similarity_threshold, "best_similarity": best, "_sid": sid, **r}


def _track_view(db, analyses, fts, by_index: dict[int, dict]) -> list[dict]:
    """Per-face status for the operator: recognizing / unknown / matched. A registered code is shown ONLY for a track whose
    person was confirmed (enough agreeing frames at the approved threshold) and whose record is still eligible now."""
    needed = max(1, settings.match_confirm_frames)
    out = []
    for i, (a, t) in enumerate(zip(analyses, fts)):
        if t is None or a.box is None:
            continue
        s = facetrack.status(t, needed)
        code = None
        if s == "matched":
            st = db.get(Student, t.confirmed)
            if st is None or monitoring_state(st) != "Active":
                s = "recognizing"  # consent withdrawn or record disabled since: never show the name
            else:
                code = st.student_code
        r = by_index.get(i)
        out.append({"track": t.id, "status": s, "box": list(a.box), "usable": a.ok, "quality": None if a.ok else a.reason,
                    "frames_matched": t.votes if t.candidate is not None else 0, "frames_needed": needed,
                    "student_code": code, "outcome": r["outcome"] if r else None})
    return out


def recognize(db: Session, cam: Camera, data: bytes, input_source: str = "live",
              engine: Optional[face.FaceEngine] = None, client: Optional[dict] = None) -> dict:
    """Run the pipeline on one frame (all faces). A similarity score is a provisional indicator, not proof."""
    engine = engine or face.get_engine()
    if cam.status == "offline":
        return technical(db, cam, "Camera offline; no recognition performed.", input_source)
    img = face.decode_image(data)
    if img is None:
        return technical(db, cam, "Frame could not be decoded.", input_source)
    return recognize_image(db, cam, img, input_source, engine, client)


def recognize_image(db: Session, cam: Camera, img, input_source: str = "live",
                    engine: Optional[face.FaceEngine] = None, client: Optional[dict] = None) -> dict:
    engine = engine or face.get_engine()
    if not engine.available:
        return technical(db, cam, "Face models not installed.", input_source)
    try:
        analyses = engine.analyze_all(img)
    except Exception:  # noqa: BLE001 - never log image data
        return technical(db, cam, "Face processing failure.", input_source)
    live = input_source == "live"
    fts = facetrack.assign(cam.id, analyses, _clock()) if live else [None] * len(analyses)  # manual photos are never tracked
    usable = [a for a in analyses if a.ok]
    if not usable:
        a = analyses[0]  # nothing identifiable: no identity event is fabricated
        stage = "no_face" if a.reason == "no_face" else "face_rejected"  # nothing found vs. a face found but unusable
        explain = input_source != "live" or client is not None or _diag_due(cam)  # a live frame is explained only when its log line is due
        frame = engine.probe(img) if stage == "no_face" and explain and hasattr(engine, "probe") else None
        if frame is not None and client:  # what the browser says it drew, next to what the server decoded (numbers only)
            frame["browser"] = client
            cw, ch, cl = client.get("width"), client.get("height"), client.get("brightness")
            frame["matches_browser"] = (cw, ch) == (frame["width"], frame["height"]) and (cl is None or abs(cl - frame["brightness"]) <= 12)
        _diag_log(cam, "rejected", faces=a.faces_detected, face_status=a.reason, **{f"frame_{k}": v for k, v in (frame or {}).items()})
        return {"outcome": "rejected", "stage": stage, "reason": a.reason, "message": a.message,
                "faces_detected": a.faces_detected, "frame": frame, "tracks": _track_view(db, analyses, fts, {})}
    templates, diag = _eligibility(db, cam)
    evidence = _evidence(img)
    by_index: dict[int, dict] = {}
    for i, a in enumerate(analyses):
        if a.ok:
            by_index[i] = _decide(db, cam, a, templates, input_source, evidence, fts[i])
    results = list(by_index.values())
    if len(results) == 1 and fts[next(iter(by_index))] is None:  # untracked fallback: another face breaks the per-person count
        _drop_pending(cam.id, keep=results[0].get("_sid"))
    tracks = _track_view(db, analyses, fts, by_index)
    for r in results:
        r.pop("_sid", None)
    first = results[0]
    diag["best_similarity"] = first.pop("best_similarity", None)  # shown to the signed-in admin and logged; never stored
    diag["threshold"] = settings.similarity_threshold
    _diag_log(cam, first["outcome"], faces=analyses[0].faces_detected, usable=len(usable), **diag)
    return {**first, "diagnostics": diag, "faces_detected": analyses[0].faces_detected, "rejected_faces": len(analyses) - len(usable),
            "tracks": tracks,
            "faces": [{"outcome": r["outcome"], "student_code": ((r["event"] or {}).get("student") or {}).get("student_code"),
                       "similarity": (r["event"] or {}).get("similarity")} for r in results]}


def _jpeg_small(data: bytes) -> Optional[bytes]:
    img = face.decode_normalized(data, 960)  # bounded memory even for a very large photo
    if img is None:
        return None
    h, w = img.shape[:2]
    s = min(1.0, 480 / max(h, w))
    if s < 1:
        img = cv2.resize(img, (int(w * s), int(h * s)))
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return buf.tobytes() if ok else None


def _jpeg_small_img(img) -> Optional[bytes]:
    h, w = img.shape[:2]
    s = min(1.0, 480 / max(h, w))
    if s < 1:
        img = cv2.resize(img, (int(w * s), int(h * s)))
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return buf.tobytes() if ok else None


def _jpeg_full(img) -> Optional[bytes]:
    """The normalised (upright, size-limited) photo as it is kept: the SAME pixels that were analysed, so a stored photo can be enrolled later with the same result."""
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return buf.tobytes() if ok else None


def inspect_upload(data: bytes) -> Optional[dict]:
    """Cheap, pre-decode checks on an uploaded photo. Returns an error dict, or None if acceptable so far."""
    if not data:
        return {"ok": False, "reason": "empty_file", "message": "The file is empty."}
    if not image_format(data):
        return {"ok": False, "reason": "bad_format", "status": 415,
                "message": "Unsupported image: only JPG, JPEG, PNG and WebP photos are accepted."}
    dims = face.image_dims(data)
    if not dims:
        return {"ok": False, "reason": "corrupt_image", "message": "The image header is damaged; the file cannot be read."}
    w, h = dims
    if face.too_many_pixels(dims):
        return {"ok": False, "reason": "image_too_large", "message":
                f"Image is {w}x{h}px ({w * h / 1e6:.0f} megapixels); the maximum is {settings.max_image_megapixels:g} megapixels "
                f"and {settings.max_image_px}px on a side."}
    return None


# Reasons that only mean "this photo cannot be used for recognition": the image itself is a valid, safely decoded file.
NOT_READY_REASONS = frozenset(face.REASONS) | {"image_too_small"}


def _analyze_upright(engine, img):
    """Analyse a photo that must contain exactly one face. If NO face is found (and only then), try it turned 90, 180 and 270 degrees, which finds a
    photo whose pixels were saved sideways without an orientation tag. The same analyser and the same quality checks decide every turn: nothing is
    relaxed, and a turn is used only when it yields exactly one face that passes all of them. Returns (result, image used, degrees turned)."""
    res = engine.analyze(img, require_single=True)
    # "no_face" is the usual sign of a sideways photo; an upside-down face is often found with a low confidence or a skewed pose instead, so those
    # two also trigger a try. Either way a turn is accepted only if it then passes EVERY check unchanged.
    if res.ok or res.reason not in ("no_face", "low_detection_score", "not_frontal") or not settings.enroll_try_rotations:
        return res, img, 0
    best = None
    for deg, code in ((90, cv2.ROTATE_90_CLOCKWISE), (180, cv2.ROTATE_180), (270, cv2.ROTATE_90_COUNTERCLOCKWISE)):
        rot = cv2.rotate(img, code)
        r = engine.analyze(rot, require_single=True)
        if r.ok and (best is None or (r.det_score or 0) > (best[0].det_score or 0)):
            best = (r, rot, deg)
    return best if best else (res, img, 0)


def _assess(db: Session, st: Student, img, engine) -> dict:
    """Everything that decides whether a decoded, normalised photo may become a template. Nothing is written."""
    h, w = img.shape[:2]
    if min(w, h) < settings.min_image_px:
        return {"ok": False, "reason": "image_too_small", "message":
                f"Image is {w}x{h}px; at least {settings.min_image_px}x{settings.min_image_px}px is needed for recognition."}
    res, used, deg = _analyze_upright(engine, img)
    if not res.ok:
        return {"ok": False, "reason": res.reason, "message": res.message}
    rows = db.execute(select(FaceTemplate.student_id, FaceTemplate.embedding)
                      .where(FaceTemplate.student_id != st.id)).all()
    other = face.match(res.feature, [(sid, load_vec(b)) for sid, b in rows], settings.similarity_threshold, 0.0)
    if other.student_id is not None:
        return {"ok": False, "reason": "duplicate_identity",
                "message": "This face already matches a different enrolled person; records are never merged automatically."}
    checks = {"format": "ok", "dimensions": f"{used.shape[1]}x{used.shape[0]}", "decoded": "ok", "faces": 1,
              "face_px": res.face_px, "detection_score": round(res.det_score or 0, 3), "quality": "ok", "duplicate_identity": "none"}
    if deg:
        checks["turned_degrees"] = deg  # the photo was sideways or upside down and was turned upright
    return {"ok": True, "feature": res.feature, "jpeg": _jpeg_small_img(used), "checks": checks, "_img": used}


def prepare_enrollment(db: Session, st: Student, data: bytes, engine: Optional[face.FaceEngine] = None) -> dict:
    """Validate a photo completely and compute its template WITHOUT writing anything.

    Returns {ok: True, feature, jpeg, checks} or {ok: False, reason, message}. Reuses the live recognition engine.
    """
    engine = engine or face.get_engine()
    if (err := inspect_upload(data)):
        return err
    w, h = face.image_dims(data)  # inspect_upload guarantees a parseable header; checked before any pixel is decoded
    if min(w, h) < settings.min_image_px:
        return {"ok": False, "reason": "image_too_small", "message":
                f"Image is {w}x{h}px; at least {settings.min_image_px}x{settings.min_image_px}px is needed for recognition."}
    img = face.decode_normalized(data, settings.enroll_max_side)
    if img is None:
        return {"ok": False, "reason": "corrupt_image", "message": "The image could not be decoded (corrupt or unsupported content)."}
    return _assess(db, st, img, engine)


def store_photo(db: Session, st: Student, data: bytes, engine: Optional[face.FaceEngine] = None) -> dict:
    """UPLOAD ONLY: keep a valid photo (encrypted) and say whether it could be enrolled. NEVER creates a face template: enrolment is a separate,
    explicit step (enroll_from_photo or the existing enroll). Any valid image is kept, whether or not a usable face was found.
    status: ready_for_enrollment (exactly one face passed every check) or stored_pending_review (kept, with the reason it cannot be used yet)."""
    engine = engine or face.get_engine()
    if len(st.photos) >= settings.max_photos_per_student:
        return {"ok": False, "reason": "limit", "status": 409, "message": f"Maximum {settings.max_photos_per_student} stored photos per person; delete one first."}
    if (err := inspect_upload(data)):
        return err
    img = face.decode_normalized(data, settings.enroll_max_side)
    if img is None:
        return {"ok": False, "reason": "corrupt_image", "message": "The image could not be decoded (corrupt or unsupported content)."}
    p = _assess(db, st, img, engine)
    if not p["ok"] and p["reason"] not in NOT_READY_REASONS:
        return p  # e.g. the face belongs to a different enrolled person: not kept
    keep = p["_img"] if p["ok"] else img
    jpeg = _jpeg_full(keep)
    if not jpeg:
        return {"ok": False, "reason": "storage_error", "status": 500, "message": "The photo could not be re-encoded; nothing was saved."}
    try:
        photo = ReferencePhoto(student_id=st.id, image=crypto.encrypt(jpeg))
        db.add(photo)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        return {"ok": False, "reason": "storage_error", "status": 500, "message": "Storage failed; nothing was saved."}
    db.refresh(st)
    if p["ok"]:
        return {"ok": True, "stored": True, "photo_id": photo.id, "status": "ready_for_enrollment", "ready": True, "templates": len(st.templates),
                "message": "Photo stored. It passes every check and can be enrolled.", "checks": p["checks"]}
    return {"ok": True, "stored": True, "photo_id": photo.id, "status": "stored_pending_review", "ready": False, "reason": p["reason"], "templates": len(st.templates),
            "message": f"Photo stored but NOT ready for recognition: {p['message']}"}


def enroll_from_photo(db: Session, st: Student, photo: ReferencePhoto, engine: Optional[face.FaceEngine] = None) -> dict:
    """ENROLL a stored photo: the explicit second step. A template is created only if exactly one face passes every existing quality check. Nothing
    changes (the photo stays as it is) otherwise."""
    if len(st.templates) >= settings.max_templates_per_student:
        return {"ok": False, "reason": "limit", "status": 409, "message": f"Maximum {settings.max_templates_per_student} templates per person; replace the photo instead."}
    try:
        data = crypto.decrypt(photo.image)
    except InvalidToken:
        return {"ok": False, "reason": "storage_error", "status": 500, "message": "The stored photo could not be read."}
    p = prepare_enrollment(db, st, data, engine)
    if not p["ok"]:
        return {**p, "status": "stored_pending_review"} if p["reason"] in NOT_READY_REASONS else p
    if st.templates:
        own = face.match(p["feature"], [(st.id, load_vec(t.embedding)) for t in st.templates], settings.similarity_threshold, 0.0)
        if own.student_id is None:
            return {"ok": False, "reason": "not_same_person", "message":
                    "This photo does not match this person's existing photos, so it was not added. To change the face on "
                    "record, use 'Replace existing photo' instead."}
    try:
        db.add(FaceTemplate(student_id=st.id, embedding=crypto.encrypt(face.to_bytes(p["feature"]))))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        return {"ok": False, "reason": "storage_error", "status": 500, "message": "Storage failed; nothing was saved."}
    db.refresh(st)
    return {"ok": True, "status": "enrolled", "ready": True, "templates": len(st.templates), "checks": p["checks"]}


def enroll(db: Session, st: Student, data: bytes, engine: Optional[face.FaceEngine] = None,
           keep_photo: bool = True) -> dict:
    """Add one template (+ optional encrypted reference photo). Nothing is written unless every check passes."""
    if len(st.templates) >= settings.max_templates_per_student:
        return {"ok": False, "reason": "limit", "message":
                f"Maximum {settings.max_templates_per_student} templates per person; replace the photo instead."}
    p = prepare_enrollment(db, st, data, engine)
    if not p["ok"]:
        if p["reason"] in NOT_READY_REASONS:
            return store_unverified_photo(db, st, data, p, keep_photo)
        return p
    if st.templates:  # an ADDITIONAL photo (e.g. head turned slightly) must be the same person as the existing ones
        own = face.match(p["feature"], [(st.id, load_vec(t.embedding)) for t in st.templates], settings.similarity_threshold, 0.0)
        if own.student_id is None:
            return {"ok": False, "reason": "not_same_person", "message":
                    "This photo does not match this person's existing photos, so it was not added. To change the face on "
                    "record, use 'Replace existing photo' instead."}
    try:
        db.add(FaceTemplate(student_id=st.id, embedding=crypto.encrypt(face.to_bytes(p["feature"]))))
        if keep_photo and settings.store_reference_photos and p["jpeg"]:
            db.add(ReferencePhoto(student_id=st.id, image=crypto.encrypt(p["jpeg"])))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        return {"ok": False, "reason": "storage_error", "status": 500, "message": "Storage failed; nothing was saved."}
    db.refresh(st)
    return {"ok": True, "ready": True, "status": "enrolled", "templates": len(st.templates), "checks": p["checks"]}


def store_unverified_photo(db: Session, st: Student, data: bytes, why: dict, keep_photo: bool = True) -> dict:
    """A valid, decodable photo that is unsuitable for recognition: keep the encrypted photo, create NO template.

    The person stays "not enrolled" (cameras never match them) until a suitable photo is enrolled.
    """
    stored = False
    jpeg = _jpeg_small(data) if keep_photo and settings.store_reference_photos else None
    if jpeg:
        try:
            db.add(ReferencePhoto(student_id=st.id, image=crypto.encrypt(jpeg)))
            db.commit()
            stored = True
        except Exception:  # noqa: BLE001
            db.rollback()
            return {"ok": False, "reason": "storage_error", "status": 500, "message": "Storage failed; nothing was saved."}
    db.refresh(st)
    return {"ok": True, "ready": False, "stored": stored, "reason": why["reason"], "status": "stored_pending_review",
            "message": f"Photo accepted but NOT ready for recognition: {why['message']}", "templates": len(st.templates)}


def replace_reference(db: Session, st: Student, data: bytes, engine: Optional[face.FaceEngine] = None) -> dict:
    """Replace ALL of a person's templates and reference photos with one validated photo, atomically.

    Everything (validation, encryption) happens before any existing row is touched; the swap itself is one
    transaction, so on any failure the previous template and photo remain intact.
    """
    p = prepare_enrollment(db, st, data, engine)
    if not p["ok"]:
        return p
    before = {"templates": len(st.templates), "photos": len(st.photos)}
    try:
        new_template = FaceTemplate(student_id=st.id, embedding=crypto.encrypt(face.to_bytes(p["feature"])))
        new_photo = ReferencePhoto(student_id=st.id, image=crypto.encrypt(p["jpeg"])) \
            if settings.store_reference_photos and p["jpeg"] else None
        for old in list(st.templates) + list(st.photos):
            db.delete(old)
        db.add(new_template)
        if new_photo:
            db.add(new_photo)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        return {"ok": False, "reason": "storage_error", "status": 500,
                "message": "Storage failed; the existing reference photo and template were kept."}
    db.refresh(st)
    return {"ok": True, "templates": len(st.templates), "before": before, "checks": p["checks"]}

def delete_person_evidence(db: Session, st: Student) -> int:
    """Remove stored evidence frames (they contain the person's face) from all events of this person."""
    n = 0
    for e in db.scalars(select(Event).where(Event.student_id == st.id, Event.evidence.is_not(None))):
        e.evidence = None
        n += 1
    return n


def delete_biometrics(db: Session, st: Student) -> None:
    for t in list(st.templates) + list(st.photos):
        db.delete(t)


SIGHTING_OUTCOMES = ("normal", "cross_branch", "rule_match")  # a registered person was matched


def district_verified(cam: Camera) -> bool:
    """True only while an administrator has confirmed the saved district label. The seeded default labels are never confirmed."""
    return bool(cam.district and cam.district_verified_at)


def apply_default_districts(db: Session) -> int:
    """Give the configured default district to cameras CAM-01..CAM-05 that have none yet. Never overwrites an edit."""
    n = 0
    for cam in db.scalars(select(Camera).where(Camera.district.is_(None))):
        d = DEFAULT_DISTRICTS.get(cam.code)
        if d:
            cam.district = d
            n += 1
    if n:
        db.commit()
    return n


def delete_person_sightings(db: Session, st: Student) -> int:
    """Consent withdrawn: remove this person's sighting records (and, by cascade, their alerts and delivery logs)."""
    rows = db.scalars(select(Event).where(Event.student_id == st.id, Event.outcome.in_(SIGHTING_OUTCOMES))).all()
    for e in rows:
        db.delete(e)
    return len(rows)


def purge_old_events(db: Session) -> int:
    if settings.retention_days <= 0:
        return 0
    cutoff = utcnow() - timedelta(days=settings.retention_days)
    old = db.scalars(select(Event).where(Event.ts < cutoff)).all()
    if settings.unknown_event_retention_days > 0:  # unidentified-face records are kept for a shorter time
        ucut = utcnow() - timedelta(days=settings.unknown_event_retention_days)
        old += db.scalars(select(Event).where(Event.outcome == "unrecognized", Event.ts < ucut, Event.ts >= cutoff)).all()
    for e in old:
        db.delete(e)  # alert rows cascade via FK ON DELETE CASCADE; evidence goes with the event
    db.commit()
    return len(old)


def purge_expired_registry(db: Session) -> int:
    """Delete templates/photos of persons whose authorisation ended more than N days ago."""
    if settings.registry_expired_purge_days <= 0:
        return 0
    cutoff = utcnow() - timedelta(days=settings.registry_expired_purge_days)
    n = 0
    for st in db.scalars(select(Student).where(Student.expires_at.is_not(None), Student.expires_at < cutoff)):
        if st.templates or st.photos:
            delete_biometrics(db, st)
            n += 1
    db.commit()
    return n









