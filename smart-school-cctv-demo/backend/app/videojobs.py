"""Runs investigation jobs one at a time in a separate process, and keeps the disk tidy.

The manager is a small background thread. `tick()` does one round of work and can be called directly (tests do): start the
next queued job, notice a finished/crashed/stuck/cancelled one, and (hourly) apply retention. Jobs left "running" by a
previous server run are marked "interrupted" at startup: their process cannot be trusted to still be there, and the person
can restart them.
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from typing import Callable, Optional

from sqlalchemy import select

from . import audit, videostore
from .config import BACKEND, settings
from .db import VideoJob, session_factory, utcnow

log = logging.getLogger("videojobs")
HEARTBEAT_STALE = timedelta(seconds=180)  # a worker silent this long is stuck (e.g. a decoder hang): it is stopped
CANCEL_GRACE = timedelta(seconds=15)       # time a worker gets to stop by itself after Cancel
RETENTION_EVERY = 3600.0


def worker_env() -> dict:
    """The worker must use exactly the server's database, key, folders and recognition settings."""
    env = dict(os.environ)
    env.update(
        DATABASE_PATH=str(settings.database_path), DATABASE_URL=settings.database_url or "", TEMPLATE_KEY_FILE=str(settings.key_file),
        TEMPLATE_ENCRYPTION_KEY=settings.encryption_key or "", INVESTIGATION_DIR=str(settings.investigation_dir),
        MODELS_DIR=str(settings.models_dir), SIMILARITY_THRESHOLD=str(settings.similarity_threshold),
        MATCH_MARGIN=str(settings.match_margin), MIN_FACE_PX=str(settings.min_face_px), MIN_DETECTION_SCORE=str(settings.min_det_score),
        MIN_SHARPNESS=str(settings.min_sharpness), MATCH_CONFIRM_FRAMES=str(settings.match_confirm_frames),
        VIDEO_ANALYSIS_DUTY=str(settings.video_duty), VIDEO_MAX_SECONDS=str(settings.video_max_seconds),
        VIDEO_CHECKPOINT_SECONDS=str(settings.video_checkpoint_s), VIDEO_MIN_FREE_BYTES=str(settings.video_min_free_bytes),
        VIDEO_MAX_SAMPLES=str(settings.video_max_samples),
        PYTHONDONTWRITEBYTECODE="1", OPENCV_LOG_LEVEL="ERROR")
    return env


def probe(path, timeout: float = 60.0) -> dict:
    """Properties of an uploaded file, read by a separate short-lived process. Raises ValueError with a safe message."""
    try:
        r = subprocess.run([sys.executable, "-m", "app.video_worker", "probe", str(path)], cwd=str(BACKEND), env=worker_env(),
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError("The file took too long to read and was rejected.") from None
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.startswith("{")]
    if not lines:  # the decoder crashed on the file
        raise ValueError("The file could not be read as a video (it may be damaged).")
    data = json.loads(lines[-1])
    if "error" in data:
        raise ValueError(data["error"])
    return data


class Handle:
    """A running worker process."""

    def __init__(self, proc: subprocess.Popen):
        self.proc = proc

    def poll(self) -> Optional[int]:
        return self.proc.poll()

    def stop(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass


def _launch(command: str, job_id: int, org_id: int) -> Handle:
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW  # the live cameras come first
    proc = subprocess.Popen([sys.executable, "-m", "app.video_worker", command, str(job_id), str(org_id)], cwd=str(BACKEND),
                            env=worker_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    return Handle(proc)


def launch_process(job_id: int, org_id: int) -> Handle:
    return _launch("run", job_id, org_id)


def launch_thumbs_process(job_id: int, org_id: int) -> Handle:
    """Creates missing thumbnails of a finished job: a separate process like the analysis itself."""
    return _launch("thumbs", job_id, org_id)


class Manager:
    def __init__(self, launcher: Callable[[int, int], "Handle"] = launch_process):
        self.launcher = launcher
        self.thumb_launcher: Callable[[int, int], "Handle"] = launch_thumbs_process
        self.mode = "analysis"  # what the running process is doing: a full analysis, or creating thumbnails for a finished one
        self.handle: Optional[Handle] = None
        self.job_id: Optional[int] = None
        self.org_id: Optional[int] = None
        self.cancel_seen: Optional[object] = None
        self._last_retention = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---- lifecycle
    def recover(self) -> int:
        """After a restart nothing is running: jobs still marked running were interrupted."""
        with session_factory(system=True) as s:
            rows = s.scalars(select(VideoJob).where(VideoJob.status == "running")).all()
            for j in rows:
                if j.resume_frame > 0 and settings.video_auto_resume and j.resumed < settings.video_resume_attempts:
                    j.status, j.resumed, j.finished_at = "queued", j.resumed + 1, None  # its position was saved: carry on where it was
                    j.error = f"The server was restarted; the analysis resumes automatically from its saved position (attempt {j.resumed} of {settings.video_resume_attempts})."
                    continue
                j.status, j.finished_at = "interrupted", utcnow()
                j.error = ("The server was restarted while this was being analysed. Its position was saved: press Resume to carry on."
                           if j.resume_frame > 0 else "The server was restarted while this was being analysed. Restart the analysis to run it again.")
            thumbs = s.scalars(select(VideoJob).where(VideoJob.thumbs_state == "running")).all()
            for j in thumbs:
                j.thumbs_state = "failed"
                j.thumbs_note = "The server was restarted while thumbnails were being created. Press Create thumbnails again. The findings are unchanged."
            s.commit()
            return len(rows) + len(thumbs)

    def start(self) -> None:
        if not settings.video_jobs_enabled:
            return
        self.recover()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="video-jobs")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self.handle is not None and self.handle.poll() is None:
            self.handle.stop()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        while not self._stop.wait(2.0):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the loop must never die; the type only is logged
                log.warning("video job manager error: %s", type(e).__name__)

    # ---- one round
    def tick(self) -> None:
        self._watch()
        if self.handle is None:
            self._start_next()
        now = time.monotonic()
        if now - self._last_retention >= RETENTION_EVERY:
            self._last_retention = now
            apply_retention()

    def _watch(self) -> None:
        if self.handle is None or self.job_id is None:
            return
        thumbs = self.mode == "thumbs"
        with session_factory(org_id=self.org_id) as s:
            job = s.get(VideoJob, self.job_id)
            code = self.handle.poll()
            if job is None:
                self.handle.stop()
                self._clear()
                return
            now = utcnow()
            running = job.thumbs_state == "running" if thumbs else job.status == "running"
            if code is None:
                if not thumbs and job.cancel_requested and running:
                    self.cancel_seen = self.cancel_seen or now
                    if now - self.cancel_seen > CANCEL_GRACE:  # the worker did not stop by itself
                        self.handle.stop()
                        job.status, job.finished_at = "cancelled", now
                        for f in list(job.findings):
                            s.delete(f)
                        videostore.delete_thumbs(job.organization_id, job.id)
                        videostore.delete_ckpt(job.organization_id, job.id)
                        job.resume_frame = 0
                        audit.log(s, "system", "", f"video analysis cancelled (job {job.id})", None, "worker stopped")
                        self._clear()
                elif job.heartbeat_at and now - job.heartbeat_at > HEARTBEAT_STALE and running:
                    self.handle.stop()
                    if thumbs:
                        job.thumbs_state, job.thumbs_note = "failed", "Creating thumbnails stopped responding and was stopped. The findings are unchanged."
                        audit.log(s, "system", "", f"video thumbnails stopped: no response (job {job.id})", None, "")
                    else:
                        self._lost(s, job, "stopped responding and was stopped", now)
                    self._clear()
                s.commit()
                return
            if running:  # the process ended without finishing: it crashed
                if thumbs:
                    job.thumbs_state = "failed"
                    job.thumbs_note = f"The thumbnail process ended unexpectedly (exit code {code}). The findings are unchanged."
                    audit.log(s, "system", "", f"video thumbnails crashed (job {job.id})", None, f"exit code {code}")
                else:
                    self._lost(s, job, f"ended unexpectedly (exit code {code})", now)
            s.commit()
        self._clear()

    @staticmethod
    def _lost(s, job: VideoJob, what: str, now) -> None:
        """The analysis process died or hung. If it had saved its position it is queued again to carry on from there (a few times), so
        a crash in hour 100 of a recording does not cost 100 hours. Without a saved position it is reported as failed."""
        if job.resume_frame > 0 and job.resumed < settings.video_resume_attempts:
            job.status, job.resumed, job.finished_at = "queued", job.resumed + 1, None
            job.error = f"The analysis process {what}; it resumes from its saved position (attempt {job.resumed} of {settings.video_resume_attempts})."
            audit.log(s, "system", "", f"video analysis resumed after an interruption (job {job.id})", None, f"attempt {job.resumed}")
            return
        job.status, job.finished_at = "failed", now
        job.error = f"The analysis process {what}. " + ("Its position was saved: press Resume to carry on." if job.resume_frame > 0 else "The video may be damaged.")
        audit.log(s, "system", "", f"video analysis crashed (job {job.id})", None, what[:60])

    def _clear(self) -> None:
        self.handle = self.job_id = self.org_id = self.cancel_seen = None
        self.mode = "analysis"

    def _start_next(self) -> None:
        with session_factory(system=True) as s:
            job = s.scalars(select(VideoJob).where(VideoJob.status == "queued", VideoJob.cancel_requested.is_(False))
                            .order_by(VideoJob.id)).first()
            mode = "analysis"
            if job is None:  # full analyses come first; then thumbnails for finished jobs, one at a time
                job = s.scalars(select(VideoJob).where(VideoJob.status == "done", VideoJob.thumbs_state == "queued").order_by(VideoJob.id)).first()
                mode = "thumbs"
            if job is None:
                return
            if mode == "analysis":
                job.status, job.started_at, job.heartbeat_at, job.progress, job.error = "running", utcnow(), utcnow(), 0.0, ""
            else:
                job.thumbs_state, job.heartbeat_at, job.thumbs_progress = "running", utcnow(), 0.0
            s.commit()
            jid, oid = job.id, job.organization_id
        try:
            self.handle = (self.launcher if mode == "analysis" else self.thumb_launcher)(jid, oid)
            self.job_id, self.org_id, self.mode = jid, oid, mode
        except Exception as e:  # noqa: BLE001
            with session_factory(org_id=oid) as s:
                job = s.get(VideoJob, jid)
                if mode == "analysis":
                    job.status, job.finished_at, job.error = "failed", utcnow(), f"The analysis could not be started ({type(e).__name__})."
                else:
                    job.thumbs_state, job.thumbs_note = "failed", f"Creating thumbnails could not be started ({type(e).__name__}). The findings are unchanged."
                s.commit()
            return
        if self.handle.poll() is not None:  # an inline launcher has already finished
            self._watch()


def apply_retention(now=None) -> dict:
    """Delete videos after VIDEO_RETENTION_DAYS and whole results after EVENT_RETENTION_DAYS, unless on legal hold; remove
    files no job refers to. Safe to run repeatedly."""
    now = now or utcnow()
    out = {"videos_deleted": 0, "jobs_deleted": 0, "orphans_removed": 0}
    with session_factory(system=True) as s:
        for job in s.scalars(select(VideoJob).where(VideoJob.hold.is_(False))).all():
            if job.status in ("queued", "running"):
                continue
            if not job.video_deleted and job.video_expires_at and job.video_expires_at <= now:
                videostore.delete_file(videostore.video_path(job.organization_id, job.stored_name))
                job.video_deleted = True
                audit.log(s, "system", "", f"video automatically deleted by retention (job {job.id})", None,
                          f"kept {settings.video_retention_days} days", org_id=job.organization_id)
                out["videos_deleted"] += 1
            if settings.retention_days > 0 and (job.finished_at or job.created_at) <= now - timedelta(days=settings.retention_days):
                videostore.delete_file(videostore.video_path(job.organization_id, job.stored_name))
                audit.log(s, "system", "", f"investigation results automatically deleted by retention (job {job.id})", None, "", org_id=job.organization_id)
                videostore.delete_thumbs(job.organization_id, job.id)
                videostore.delete_ckpt(job.organization_id, job.id)
                s.delete(job)
                out["jobs_deleted"] += 1
        s.commit()
        keep = {(j.organization_id, j.stored_name) for j in s.scalars(select(VideoJob)).all() if not j.video_deleted}
    if not videostore.sync_service():  # a synced copy of the database may be older than the files: never judge thumbnails by it
        with session_factory(system=True) as s:
            out["orphans_removed"] += videostore.remove_orphan_thumbs({(j.organization_id, j.id) for j in s.scalars(select(VideoJob)).all()})
    out["orphans_removed"] += videostore.remove_orphans(keep, videos=not videostore.sync_service())  # synced folder: never delete a video the database does not know
    return out


manager = Manager()
