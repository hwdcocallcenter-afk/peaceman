"""Video Investigation API: upload a recorded video, follow its analysis, review the findings, play the relevant segment.

Historical analysis only. It never creates an Event or Alert, so it can never send an alert, email or SMS. Everything is
local: the video stays on this computer, nothing is sent to any outside service. Findings are provisional model output until a
person reviews them.
"""
import asyncio
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit, serverlock, videojobs, videostore
from .config import settings
from .db import Branch, VideoFinding, VideoJob, utcnow

CHUNK = 1024 * 1024
CLIP_PADDING_S = 3.0
UNVERIFIED = "Model finding (unverified): a candidate until a person has reviewed it."


def _iso(dt) -> Optional[str]:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def hms(sec: float) -> str:
    s = int(max(0, sec))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def check_limits(duration_s: float, interval: float) -> None:
    """The configurable limits: how long a recording may be, and how many frames one job may analyse (duration / interval)."""
    if duration_s > settings.video_max_seconds:
        raise HTTPException(413, f"The video is {hms(duration_s)} long; the limit is {hms(settings.video_max_seconds)}.")
    samples = math.ceil(duration_s / interval)
    if samples > settings.video_max_samples:
        need = math.ceil(duration_s / settings.video_max_samples * 100) / 100
        raise HTTPException(422, f"Checking a frame every {interval:g} s, this video needs {samples:,} analysed frames; the limit is {settings.video_max_samples:,}. "
                                 f"Use an interval of at least {need:g} seconds, or a shorter recording.")


AUTO_ALL_UP_TO_S = 7200  # recordings up to 2 hours list every face by default; longer ones list registered people only (see resolve_scope)


def resolve_scope(scope: Optional[str], duration_s: float) -> str:
    """"all" lists every face (registered, uncertain, unknown); "registered" stores only confirmed registered people and counts the rest.
    Not chosen: short recordings keep everything, long ones (over 2 hours) default to registered people only so a week of footage does not
    produce a flood of rows nobody asked for."""
    if scope in (None, ""):
        return "all" if duration_s <= AUTO_ALL_UP_TO_S else "registered"
    if scope not in ("all", "registered"):
        raise HTTPException(422, "The scope must be 'all' or 'registered'.")
    return scope


def estimate(job: VideoJob) -> dict:
    """How long the analysis takes: from its measured speed once it has run for a while, otherwise from a configured typical speed."""
    total = math.ceil(job.duration_s / job.interval_s) if job.duration_s > 0 and job.interval_s > 0 else 0
    done = min(job.frames_done, total)
    measured = job.speed_fps > 0.05
    speed = job.speed_fps if measured else (1000.0 / max(settings.video_est_ms_per_sample, 1.0)) * settings.video_duty
    left = 0.0 if job.status == "done" else max(0, total - done) / max(speed, 0.001)
    return {"samples_total": total, "samples_done": done, "seconds_left": round(left), "basis": "measured" if measured else "typical speed (not measured yet)",
            "samples_per_second": round(speed, 2)}


def _counts(job: VideoJob, now) -> dict:
    c = {"confirmed": 0, "uncertain": 0, "unknown": 0}
    for f in job.findings:
        c[_shown_kind(f, now)[0]] += 1
    return c


def _shown_kind(f: VideoFinding, now) -> tuple[str, bool]:
    """(lane, identity_hidden). A confirmed finding is only shown as confirmed while that person's record is STILL eligible
    (active, approved, consent granted, in date): consent withdrawn after the analysis hides the identity again."""
    from .service import monitoring_state
    if f.kind == "confirmed" and (f.student is None or monitoring_state(f.student, now) != "Active"):
        return "uncertain", True
    return f.kind, False


INTERVAL_HELP = ("The interval is how often a frame is checked. A person who is in view for less than the interval can be missed, and one in view for about "
                 "twice the interval or longer is reliably seen. 0.5 s catches brief appearances but takes the longest; 2 s is 4 times faster and can miss someone "
                 "who crosses the picture in a second; 5 s is fastest and suits people who stay in view for several seconds, such as at a desk or a door.")


def _disk() -> dict:
    free = videostore.free_bytes()
    low = free < settings.video_min_free_bytes * 2
    return {"free_bytes": free, "min_free_bytes": settings.video_min_free_bytes, "low": low,
            "warning": (f"Only {free / 1024 ** 3:.1f} GB of disk space is free. At least {settings.video_min_free_bytes / 1024 ** 3:.0f} GB must remain, so "
                        "new recordings may be refused and a running analysis may pause.") if low else None}


def job_dict(job: VideoJob, now=None) -> dict:
    now = now or utcnow()
    state = "deleted" if job.video_deleted else videostore.file_state(job.organization_id, job.stored_name, job.size_bytes)
    return {
        "id": job.id, "status": job.status, "progress": round(job.progress, 3), "original_name": job.original_name,
        "size_bytes": job.size_bytes, "site": {"id": job.branch_id, "name": job.branch.name}, "purpose": job.purpose,
        "interval_s": job.interval_s, "duration_s": round(job.duration_s, 1), "fps": round(job.fps, 2),
        "resolution": f"{job.width}x{job.height}", "created_by": job.created_by, "created_at": _iso(job.created_at),
        "started_at": _iso(job.started_at), "finished_at": _iso(job.finished_at), "error": job.error,
        "recorded_start": _iso(job.recorded_start), "hold": job.hold, "video_available": state == "ok", "video_state": state,
        "video_expires_at": None if job.video_deleted else _iso(job.video_expires_at), "video_deleted": job.video_deleted,
        "frames_done": job.frames_done, "brief_ignored": job.brief_ignored, "codec": job.codec, "scope": job.scope, "source": job.source,
        "resumed": job.resumed, "can_resume": job.status in ("interrupted", "failed") and job.resume_frame > 0 and state == "ok",
        "checkpoint_at": _iso(job.checkpoint_at), "not_stored": {"unknown": job.unknown_seen, "uncertain": job.uncertain_seen}, "estimate": estimate(job),
        "thumbs": {"state": job.thumbs_state, "note": job.thumbs_note, "progress": round(job.thumbs_progress, 3)},
        "counts": _counts(job, now) if job.status == "done" else None,
        "notice": "Historical analysis: no alerts, emails or SMS are sent from recorded video. Everything stays on this computer.",
    }


def finding_dict(f: VideoFinding, job: VideoJob, now) -> dict:
    lane, hidden = _shown_kind(f, now)
    a, b = hms(f.start_s), hms(f.end_s)
    span = a if a == b else f"{a}-{b}"
    person = None
    if lane == "confirmed":
        person = {"student_code": f.student.student_code, "full_name": f.student.full_name}
        text = (f"Model finding (unverified): a face matching {f.student.student_code} was visible {span} (video time), in "
                f"{f.matched_frames} matching frames, best similarity {f.best_similarity:.2f}. A match is a candidate until a person confirms it.")
    elif lane == "unknown":
        text = (f"A face was visible {span} (video time) and did not match any registered, eligible person. "
                "This is not a security finding by itself.")
    else:
        why = ("Identity hidden: this person's record is no longer eligible (consent withdrawn, disabled or expired)."
               if hidden else f.note)
        text = f"A face was detected {span} (video time), but the evidence is not enough to say who it is. {why}"
    if f.review_status != "unreviewed":
        text += f" Reviewed by {f.reviewed_by}: {f.review_status}."
    clock = None
    if job.recorded_start:
        clock = {"from": _iso(job.recorded_start + timedelta(seconds=f.start_s)), "to": _iso(job.recorded_start + timedelta(seconds=f.end_s)),
                 "note": "Clock time is the start time entered by the uploader plus the video time; it is not verified."}
    return {"id": f.id, "lane": lane, "identity_hidden": hidden, "student": person, "start_s": round(f.start_s, 2),
            "end_s": round(f.end_s, 2), "video_time": span, "clip": {"from": max(0.0, round(f.start_s - CLIP_PADDING_S, 2)),
                                                                     "to": round(f.end_s + CLIP_PADDING_S, 2)},
            "frames": f.frames, "usable_frames": f.usable_frames, "matched_frames": f.matched_frames if lane == "confirmed" else None,
            "best_similarity": f.best_similarity if lane == "confirmed" else None, "description": text,
            "unverified": f.review_status == "unreviewed", "label": "Not yet reviewed by a person." if f.review_status == "unreviewed" else "Reviewed by a person.",
            "review": {"status": f.review_status, "by": f.reviewed_by, "at": _iso(f.reviewed_at), "reason": f.review_reason},
            # a confirmed person's face is only ever served while that person's record is still eligible
            "thumb_url": f"/api/investigations/{job.id}/findings/{f.id}/thumb" if f.has_thumb and not hidden else None,
            "boxes": _boxes(f),
            "clock_time": clock}


def _boxes(f: VideoFinding) -> list:
    """[[t, x, y, w, h], ...] as fractions of the frame, for the overlay on the player. Positions only; no pixels."""
    try:
        v = json.loads(f.boxes) if f.boxes else []
        return [s for s in v if isinstance(s, list) and len(s) == 5]
    except ValueError:
        return []


class ImportIn(BaseModel):
    filename: str = Field(min_length=5, max_length=130)
    branch_id: int
    purpose: str = Field(min_length=3, max_length=200)
    interval_s: Optional[float] = None
    recorded_start: Optional[str] = None
    scope: Optional[str] = None


class Review(BaseModel):
    decision: Literal["confirmed", "rejected"]
    reason: str = Field(min_length=3, max_length=300)


class Hold(BaseModel):
    hold: bool


def build_router(require_user, require_admin, get_db) -> APIRouter:
    r = APIRouter(prefix="/api/investigations", tags=["investigations"])

    def audit_(db: Session, request: Request, user: str, action: str, detail: str = "", code: int = 200) -> None:
        audit.log(db, user, getattr(request.state, "role", ""), action, code, detail)

    def reviewer_or_admin(request: Request, user: str = Depends(require_user)) -> str:
        if request.state.role not in ("admin", "reviewer"):
            raise HTTPException(403, "Reviewer or administrator role required.")
        return user

    def get_job(db: Session, jid: int) -> VideoJob:
        job = db.get(VideoJob, jid)  # tenancy: another organization's job is simply "not found"
        if job is None:
            raise HTTPException(404, "Investigation not found.")
        return job

    @r.get("/config")
    def config(request: Request, db: Session = Depends(get_db), _: str = Depends(require_user)):
        storage = videostore.storage_info()
        problem = storage["refused"]
        can = request.state.role == "admin" and settings.video_jobs_enabled and not problem
        why = (None if can else "Only administrators can upload videos." if request.state.role != "admin"
               else "Video investigation is turned off (VIDEO_JOBS_ENABLED)." if not settings.video_jobs_enabled else problem)
        return {"enabled": settings.video_jobs_enabled, "storage_problem": problem, "storage": storage,
                "sync_warnings": list(serverlock.last_warnings), "can_upload": can, "upload_blocked_reason": why,
                "computer": serverlock.computer(),
                "max_bytes": settings.video_max_bytes, "max_seconds": settings.video_max_seconds,
                "interval": {"min": 0.25, "max": 5.0, "default": settings.video_default_interval},
                "video_retention_days": settings.video_retention_days, "results_retention_days": settings.retention_days,
                "formats": ["MP4 (H.264)"], "max_active_jobs": settings.video_max_active,
                "max_samples": settings.video_max_samples, "import_max_bytes": settings.video_import_max_bytes, "auto_all_up_to_s": AUTO_ALL_UP_TO_S,
                "disk": _disk(), "inbox_label": "investigation_videos/inbox/" if storage["synced"] else str(videostore.root() / "inbox"),
                "interval_help": INTERVAL_HELP,
                "sites": [{"id": b.id, "name": b.name} for b in db.scalars(select(Branch).order_by(Branch.id))],
                "notice": "Recorded video is analysed on this computer only. Nothing is sent to any outside service, and no alerts or emails are sent."}

    @r.get("")
    def list_jobs(db: Session = Depends(get_db), _: str = Depends(require_user)):
        now = utcnow()
        return [job_dict(j, now) for j in db.scalars(select(VideoJob).order_by(VideoJob.id.desc()).limit(100))]

    @r.get("/inbox")
    def inbox(request: Request, _: str = Depends(require_admin)):
        """Recordings placed in the inbox folder (inside the shared workspace) that can be registered without uploading them."""
        return {"folder": "investigation_videos/inbox/" if videostore.storage_info()["synced"] else str(videostore.root() / "inbox"),
                "files": videostore.list_inbox(), "max_bytes": settings.video_import_max_bytes,
                "how": "Copy or move an MP4 into this folder (on any computer that syncs it), wait for the sync to finish, then choose it here. "
                       "It is moved into the job's own folder; nothing is uploaded."}

    @r.get("/{jid}")
    def one(jid: int, db: Session = Depends(get_db), _: str = Depends(require_user)):
        return job_dict(get_job(db, jid))

    @r.post("", status_code=201)
    async def upload(request: Request, video: UploadFile = File(...), branch_id: int = Form(...), purpose: str = Form(..., min_length=3, max_length=200),
                     interval_s: float = Form(None), recorded_start: Optional[str] = Form(None), scope: Optional[str] = Form(None), db: Session = Depends(get_db),
                     user: str = Depends(require_admin)):
        interval = settings.video_default_interval if interval_s is None else interval_s
        if not (0.25 <= interval <= 5.0):
            raise HTTPException(422, "The sampling interval must be between 0.25 and 5 seconds.")
        if not settings.video_jobs_enabled:
            raise HTTPException(503, "Video investigation is turned off.")
        if (problem := videostore.storage_info()["refused"]):
            raise HTTPException(503, problem)
        if db.get(Branch, branch_id) is None:
            raise HTTPException(422, "Choose the site this footage is from.")
        start_dt = None
        if recorded_start:
            try:
                start_dt = datetime.fromisoformat(recorded_start.replace("Z", "+00:00"))
                start_dt = (start_dt.astimezone(timezone.utc) if start_dt.tzinfo else start_dt).replace(tzinfo=None)
            except ValueError:
                raise HTTPException(422, "The recording start time is not a valid date and time.") from None
        active = db.scalar(select(func.count(VideoJob.id)).where(VideoJob.status.in_(("queued", "running")))) or 0
        if active >= settings.video_max_active:
            raise HTTPException(429, "Too many analyses are waiting. Wait for one to finish or cancel one.")
        name = videostore.sanitize_name(video.filename or "")
        if not name.lower().endswith(".mp4"):
            audit_(db, request, user, "investigation upload rejected", "reason=not_mp4", 415)
            raise HTTPException(415, "Only MP4 files are accepted.")
        hint = int(request.headers.get("content-length") or 0)
        need = min(hint or settings.video_max_bytes, settings.video_max_bytes)
        if videostore.free_bytes() < need * 1.2 + settings.video_min_free_bytes:
            raise HTTPException(507, "There is not enough free disk space on this computer for that video (the video itself and a safety margin of "
                                     f"{settings.video_min_free_bytes / 1024 ** 3:.0f} GB).")
        org = request.state.org
        stored = videostore.new_stored_name()
        final = videostore.video_path(org, stored)
        part = final.with_suffix(".part")
        size, head = 0, b""
        try:
            with open(part, "wb") as out:
                while chunk := await video.read(CHUNK):
                    if not head:
                        head = chunk[:12]
                    size += len(chunk)
                    if size > settings.video_max_bytes:
                        raise HTTPException(413, f"The video is larger than the limit of {settings.video_max_bytes // 1024 ** 2} MB.")
                    out.write(chunk)
            if size == 0 or head[4:8] != b"ftyp":
                raise HTTPException(415, "That file is not an MP4 video (its contents do not match).")
            try:
                props = await asyncio.to_thread(videojobs.probe, part)
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
            check_limits(props["duration_s"], interval)
            scope_ = resolve_scope(scope, props["duration_s"])
            part.replace(final)
        except HTTPException as e:
            videostore.delete_file(part)
            audit_(db, request, user, "investigation upload rejected", f"reason={e.detail}"[:200], e.status_code)
            raise
        except BaseException:
            videostore.delete_file(part)
            raise
        now = utcnow()
        job = VideoJob(created_by=user, original_name=name, stored_name=stored, size_bytes=size, branch_id=branch_id, purpose=purpose.strip(),
                       recorded_start=start_dt, interval_s=interval, status="queued", duration_s=props["duration_s"], fps=props["fps"],
                       width=props["width"], height=props["height"], codec=props.get("codec", ""), scope=scope_, source="upload",
                       video_expires_at=now + timedelta(days=settings.video_retention_days) if settings.video_retention_days > 0 else None)
        db.add(job)
        db.commit()
        audit_(db, request, user, f"investigation upload accepted (job {job.id})",
               f"site={branch_id} size={size} duration={int(props['duration_s'])}s interval={interval}s purpose recorded")
        return job_dict(job)

    @r.post("/import", status_code=201)
    async def import_file(body: "ImportIn", request: Request, db: Session = Depends(get_db), user: str = Depends(require_admin)):
        """Register a recording that already sits in the inbox folder: no upload, no copy. For recordings too large for a browser upload."""
        interval = settings.video_default_interval if body.interval_s is None else body.interval_s
        if not (0.25 <= interval <= 5.0):
            raise HTTPException(422, "The sampling interval must be between 0.25 and 5 seconds.")
        if not settings.video_jobs_enabled:
            raise HTTPException(503, "Video investigation is turned off.")
        if (problem := videostore.storage_info()["refused"]):
            raise HTTPException(503, problem)
        if db.get(Branch, body.branch_id) is None:
            raise HTTPException(422, "Choose the site this footage is from.")
        start_dt = None
        if body.recorded_start:
            try:
                start_dt = datetime.fromisoformat(body.recorded_start.replace("Z", "+00:00"))
                start_dt = (start_dt.astimezone(timezone.utc) if start_dt.tzinfo else start_dt).replace(tzinfo=None)
            except ValueError:
                raise HTTPException(422, "The recording start time is not a valid date and time.") from None
        active = db.scalar(select(func.count(VideoJob.id)).where(VideoJob.status.in_(("queued", "running")))) or 0
        if active >= settings.video_max_active:
            raise HTTPException(429, "Too many analyses are waiting. Wait for one to finish or cancel one.")
        src = videostore.inbox_file(body.filename)
        if src is None:
            raise HTTPException(404, "That file is not in the inbox folder (use its plain file name, an .mp4).")
        free = videostore.free_bytes()
        if free < settings.video_min_free_bytes:
            raise HTTPException(507, f"Only {free / 1024 ** 3:.1f} GB of disk space is free; at least {settings.video_min_free_bytes / 1024 ** 3:.0f} GB must remain.")
        size = src.stat().st_size
        if size > settings.video_import_max_bytes:
            raise HTTPException(413, f"The file is {size / 1024 ** 3:.1f} GB; the limit is {settings.video_import_max_bytes / 1024 ** 3:.0f} GB.")
        if time.time() - src.stat().st_mtime < 20 or not await asyncio.to_thread(videostore.stable, src):
            raise HTTPException(409, "The file is still being written or synced (its size or time is changing). Wait for the copy or the Dropbox sync to finish, then try again.")
        if videostore._online_only(src.stat()):
            raise HTTPException(409, videostore.STATE_TEXT["online_only"])
        try:
            with open(src, "rb") as fh:
                if fh.read(12)[4:8] != b"ftyp":
                    raise HTTPException(415, "That file is not an MP4 video (its contents do not match).")
            props = await asyncio.to_thread(videojobs.probe, src, 180.0)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        check_limits(props["duration_s"], interval)
        scope_ = resolve_scope(body.scope, props["duration_s"])
        stored = videostore.new_stored_name()
        final = videostore.video_path(request.state.org, stored)
        os.replace(src, final)  # same drive, inside the workspace: instant. The original name stays on the job; the file now lives in the job's own folder.
        now = utcnow()
        job = VideoJob(created_by=user, original_name=videostore.sanitize_name(body.filename), stored_name=stored, size_bytes=size, branch_id=body.branch_id,
                       purpose=body.purpose.strip(), recorded_start=start_dt, interval_s=interval, status="queued", duration_s=props["duration_s"], fps=props["fps"],
                       width=props["width"], height=props["height"], codec=props.get("codec", ""), scope=scope_, source="import",
                       video_expires_at=now + timedelta(days=settings.video_retention_days) if settings.video_retention_days > 0 else None)
        db.add(job)
        db.commit()
        audit_(db, request, user, f"investigation recording registered from the inbox (job {job.id})",
               f"site={body.branch_id} size={size} duration={int(props['duration_s'])}s interval={interval}s scope={scope_}")
        return job_dict(job)

    @r.get("/{jid}/findings")
    def findings(jid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_user)):
        job = get_job(db, jid)
        now = utcnow()
        items = [finding_dict(f, job, now) for f in job.findings]
        if job.status == "done":  # the page polls while an analysis runs; only a view of finished results is worth an audit entry
            audit_(db, request, user, f"investigation results viewed (job {job.id})", f"findings={len(items)}")
        return {"job": job_dict(job, now), "findings": items,
                "lanes": {"confirmed": "Confirmed identities (registered, eligible people)",
                          "uncertain": "Uncertain detections (not enough evidence; no identity claimed)",
                          "unknown": "Unknown faces (not a registered person; not a security finding by itself)"},
                "notice": UNVERIFIED}

    @r.get("/{jid}/findings/{fid}/thumb")
    def thumb(jid: int, fid: int, db: Session = Depends(get_db), _: str = Depends(require_user)):
        job = get_job(db, jid)
        f = db.get(VideoFinding, fid)
        if f is None or f.job_id != job.id or not f.has_thumb:
            raise HTTPException(404, "No thumbnail.")
        if _shown_kind(f, utcnow())[1]:  # consent withdrawn or record no longer eligible: the face is not shown any more
            raise HTTPException(404, "No thumbnail.")
        data = videostore.read_thumb(job.organization_id, job.id, f.id)
        if data is None:
            raise HTTPException(404, "The thumbnail file was not found (it may not have synced to this computer yet).")
        return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @r.get("/{jid}/video")
    def play(jid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_user)):
        job = get_job(db, jid)
        if job.video_deleted:
            raise HTTPException(410, "This video was deleted (retention or manual deletion). The findings remain until they expire.")
        state = videostore.file_state(job.organization_id, job.stored_name, job.size_bytes)
        if state == "incomplete":
            raise HTTPException(409, "The video file here is not complete yet. Dropbox may still be syncing it; try again in a minute.")
        if state != "ok":
            raise HTTPException(404, "The video file was not found in the investigation folder (it may not have synced to this computer yet).")
        path = videostore.video_path(job.organization_id, job.stored_name)
        rng = request.headers.get("range", "")
        if not rng or rng.startswith("bytes=0-"):  # a player makes many range requests: record one entry per viewing
            audit_(db, request, user, f"investigation video played (job {job.id})")
        return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @r.post("/{jid}/cancel")
    def cancel(jid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_admin)):
        job = get_job(db, jid)
        if job.status == "queued":
            job.status, job.finished_at = "cancelled", utcnow()
            if job.resume_frame > 0:  # a queued job waiting to resume: cancelling it discards what the earlier run had saved
                for f in list(job.findings):
                    db.delete(f)
                videostore.delete_thumbs(job.organization_id, job.id)
                videostore.delete_ckpt(job.organization_id, job.id)
                job.resume_frame = 0
        elif job.status == "running":
            job.cancel_requested = True  # the worker notices within a second or two
        else:
            raise HTTPException(409, "This analysis is not waiting or running.")
        db.commit()
        audit_(db, request, user, f"investigation cancel requested (job {job.id})")
        return job_dict(job)

    @r.post("/{jid}/resume")
    def resume(jid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_admin)):
        """Carry on an interrupted or failed analysis from its saved position. The findings it already has are kept."""
        job = get_job(db, jid)
        if job.status not in ("interrupted", "failed") or job.resume_frame <= 0:
            raise HTTPException(409, "Only an interrupted or failed analysis that saved its position can be resumed.")
        state = videostore.file_state(job.organization_id, job.stored_name, job.size_bytes)
        if job.video_deleted or state != "ok":
            raise HTTPException(409 if state == "incomplete" else 410, videostore.STATE_TEXT.get(state, "The video is not available, so the analysis cannot continue."))
        if videostore.read_ckpt(job.organization_id, job.id) is None:
            raise HTTPException(409, "The saved position cannot be read (it may not have synced yet). Use Restart to analyse again from the beginning.")
        active = db.scalar(select(func.count(VideoJob.id)).where(VideoJob.status.in_(("queued", "running")))) or 0
        if active >= settings.video_max_active:
            raise HTTPException(429, "Too many analyses are waiting.")
        job.status, job.error, job.cancel_requested, job.finished_at, job.resumed = "queued", "", False, None, job.resumed + 1
        db.commit()
        audit_(db, request, user, f"investigation analysis resumed (job {job.id})", f"from frame {job.resume_frame}")
        return job_dict(job)

    @r.post("/{jid}/restart")
    def restart(jid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_admin)):
        job = get_job(db, jid)
        if job.status not in ("interrupted", "failed", "cancelled", "done"):
            raise HTTPException(409, "Only a finished, interrupted, failed or cancelled analysis can be run again.")
        if job.video_deleted:
            raise HTTPException(410, "The video was deleted, so it cannot be analysed again.")
        active = db.scalar(select(func.count(VideoJob.id)).where(VideoJob.status.in_(("queued", "running")))) or 0
        if active >= settings.video_max_active:
            raise HTTPException(429, "Too many analyses are waiting.")
        for f in list(job.findings):
            db.delete(f)
        videostore.delete_thumbs(job.organization_id, job.id)
        videostore.delete_ckpt(job.organization_id, job.id)
        job.resume_frame, job.resumed, job.checkpoint_at = 0, 0, None
        job.status, job.progress, job.error, job.cancel_requested, job.finished_at, job.frames_done = "queued", 0.0, "", False, None, 0
        db.commit()
        audit_(db, request, user, f"investigation analysed again (job {job.id})")
        return job_dict(job)

    @r.post("/{jid}/thumbnails")
    def make_thumbnails(jid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_admin)):
        """Create the missing face boxes and thumbnails of a FINISHED analysis from its original video. The findings (who, when, how
        similar, what a reviewer decided) are never changed and nothing is deleted; only the missing pictures are filled in."""
        job = get_job(db, jid)
        if job.status != "done":
            raise HTTPException(409, "Thumbnails can only be created for a finished analysis.")
        if job.thumbs_state in ("queued", "running"):
            raise HTTPException(409, "Thumbnails are already being created for this video.")
        state = videostore.file_state(job.organization_id, job.stored_name, job.size_bytes)
        if job.video_deleted or state == "missing":
            raise HTTPException(410, "The video file is not available (deleted, or not synced to this computer yet), so thumbnails cannot be created.")
        if state == "incomplete":
            raise HTTPException(409, "The video file here is not complete yet. Dropbox may still be syncing it; try again in a minute.")
        job.thumbs_state, job.thumbs_note, job.thumbs_progress = "queued", "", 0.0
        db.commit()
        audit_(db, request, user, f"investigation thumbnails requested (job {job.id})", "findings are not changed")
        return job_dict(job)

    @r.post("/{jid}/hold")
    def hold(jid: int, body: Hold, request: Request, db: Session = Depends(get_db), user: str = Depends(require_admin)):
        job = get_job(db, jid)
        job.hold = body.hold
        db.commit()
        audit_(db, request, user, f"investigation legal hold {'set' if body.hold else 'released'} (job {job.id})")
        return job_dict(job)

    @r.post("/{jid}/findings/{fid}/review")
    def review(jid: int, fid: int, body: Review, request: Request, db: Session = Depends(get_db), user: str = Depends(reviewer_or_admin)):
        job = get_job(db, jid)
        f = db.get(VideoFinding, fid)
        if f is None or f.job_id != job.id:
            raise HTTPException(404, "Finding not found.")
        f.review_status, f.reviewed_by, f.reviewed_at, f.review_reason = body.decision, user, utcnow(), body.reason.strip()
        db.commit()
        audit_(db, request, user, f"investigation finding reviewed (job {job.id}, finding {f.id})", f"decision={body.decision}")  # never the note text
        return finding_dict(f, job, utcnow())

    @r.delete("/{jid}")
    def delete(jid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_admin)):
        job = get_job(db, jid)
        if job.status == "running":
            raise HTTPException(409, "Cancel the running analysis first.")
        if job.hold:
            raise HTTPException(409, "This investigation is on legal hold. Release the hold first.")
        videostore.delete_file(videostore.video_path(job.organization_id, job.stored_name))
        videostore.delete_thumbs(job.organization_id, job.id)
        videostore.delete_ckpt(job.organization_id, job.id)
        jid_ = job.id
        db.delete(job)
        db.commit()
        audit_(db, request, user, f"investigation deleted (job {jid_})", "video file, thumbnails and findings removed")
        return {"deleted": jid_}

    return r
