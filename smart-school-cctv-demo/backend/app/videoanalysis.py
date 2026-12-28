"""Analyse one uploaded recording, locally. Runs inside the separate worker process (video_worker.py), never in the web server.

It reuses the live pipeline unchanged: face.analyze_all (detection + the same quality checks), a facetrack.Tracker (its own
instance, timed by the VIDEO's clock), face.match with the approved similarity threshold and margin, and the same eligibility
rules (active, approved, consent granted, in date, authorised at the site). Nothing is sent anywhere. Results are text rows in
video_findings, never Events or Alerts, so no alert, email or SMS can result from historical footage.

Long recordings (up to 168 hours): the video is read one frame at a time and never held in memory. A face is turned into a finding
as soon as it has left the picture (so memory holds only the faces currently in view), and the position is saved every
VIDEO_CHECKPOINT_SECONDS. An interrupted analysis (crash, restart, full disk) resumes from its last checkpoint with the findings it
already had. A checkpoint holds only positions, counts and one small crop per face in view, encrypted with the application key;
no embedding is ever written to disk, and the checkpoint is deleted when the job ends.
"""
import base64
import itertools
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional

import cv2
import numpy as np
from sqlalchemy import func, select

from . import audit, face, facetrack, videostore
from .config import settings
from .db import Student, VideoFinding, VideoJob, session_factory, utcnow

log = logging.getLogger("videoanalysis")
_STATUS_COLUMNS = ["status", "cancel_requested", "thumbs_state"]
MAX_FINDINGS = 5000
PROGRESS_EVERY_S = 1.0
CKPT_VERSION = 1


class ProbeError(Exception):
    """The file is not a usable video. The message is safe to show to the user."""


class Paused(Exception):
    """The analysis stopped on purpose and saved its position (disk almost full, or the file changed). The message says what to do."""


def probe_file(path) -> dict:
    """Open the file with OpenCV and read its basic properties. Run in a short-lived subprocess, because a damaged file
    can crash a decoder and that must never take the web server down with it."""
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise ProbeError("The file could not be opened as a video. Use an MP4 with H.264 video.")
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
        frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        ok, first = cap.read()
        if not ok or first is None or not first.size:
            raise ProbeError("The video has no readable picture (damaged, or an unsupported codec such as H.265).")
        if not (1.0 <= fps <= 240.0) or frames < 1 or w < 64 or h < 64:
            raise ProbeError("The video's length, frame rate or size cannot be determined, so it cannot be analysed.")
        fcc = int(cap.get(cv2.CAP_PROP_FOURCC) or 0)
        codec = "".join(chr((fcc >> (8 * i)) & 0xFF) for i in range(4)).strip().strip("\x00").lower()
        return {"fps": fps, "frames": int(frames), "width": w, "height": h, "duration_s": frames / fps,
                "codec": codec if codec.isprintable() else ""}
    finally:
        cap.release()


# ---------------------------------------------------------------- eligibility (the same rules as live)
def eligible_templates(db, branch_id: int) -> list[tuple[int, object]]:
    """Eligible enrolled people for footage from `branch_id`: the same policy as live recognition (any site of the organisation). The
    session is organisation-bound (run_job), so people of other organisations are never read here. `branch_id` is kept for callers."""
    from . import service
    now = utcnow()
    out: list = []
    for st in db.scalars(select(Student)):
        if not st.templates or service.monitoring_state(st, now) != "Active":
            continue
        out.extend((st.id, service.load_vec(t.embedding)) for t in st.templates)
    return out


# ---------------------------------------------------------------- one followed face
@dataclass
class Rec:
    track: facetrack.Track
    first_s: float
    last_s: float
    frames: int = 0
    usable: int = 0
    ambiguous: int = 0
    matches: dict = field(default_factory=dict)      # student id -> matching frames
    best: dict = field(default_factory=dict)         # student id -> best similarity
    span: dict = field(default_factory=dict)         # student id -> (first matching time, last matching time)
    confirmed: set = field(default_factory=set)      # people ever confirmed in this track
    reasons: Counter = field(default_factory=Counter)  # why unusable frames were unusable
    samples: list = field(default_factory=list)      # (t, x, y, w, h) as fractions of the frame: where the face was
    crop: tuple = (-1.0, b"")                        # (quality, small JPEG of the best face crop)

    def to_state(self) -> dict:
        return {"track": self.track.id, "first_s": self.first_s, "last_s": self.last_s, "frames": self.frames, "usable": self.usable,
                "ambiguous": self.ambiguous, "matches": {str(k): v for k, v in self.matches.items()}, "best": {str(k): v for k, v in self.best.items()},
                "span": {str(k): list(v) for k, v in self.span.items()}, "confirmed": sorted(self.confirmed), "reasons": dict(self.reasons),
                "samples": [list(s) for s in self.samples], "crop": [self.crop[0], base64.b64encode(self.crop[1]).decode("ascii")]}

    @staticmethod
    def from_state(d: dict, track: facetrack.Track) -> "Rec":
        return Rec(track=track, first_s=d["first_s"], last_s=d["last_s"], frames=d["frames"], usable=d["usable"], ambiguous=d["ambiguous"],
                   matches={int(k): v for k, v in d["matches"].items()}, best={int(k): v for k, v in d["best"].items()},
                   span={int(k): tuple(v) for k, v in d["span"].items()}, confirmed=set(d["confirmed"]), reasons=Counter(d["reasons"]),
                   samples=[tuple(s) for s in d["samples"]], crop=(d["crop"][0], base64.b64decode(d["crop"][1])))


CROP_PAD = 0.25     # extra margin around the detected face
CROP_MAX = 160      # thumbnails are small
PIXELATE_BLOCK = 14  # unknown and uncertain faces are shown as a coarse mosaic: enough to tell faces apart, not to recognise one
MAX_SAMPLES = 4000


def face_crop(frame, box):
    """A small JPEG of the face with a margin, or None."""
    h, w = frame.shape[:2]
    x, y, bw, bh = box
    px, py = int(bw * CROP_PAD), int(bh * CROP_PAD)
    x0, y0, x1, y1 = max(0, x - px), max(0, y - py), min(w, x + bw + px), min(h, y + bh + py)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    crop = frame[y0:y1, x0:x1]
    s = CROP_MAX / max(crop.shape[:2])
    if s < 1.0:
        crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 82])
    return buf.tobytes() if ok else None


def thumb_for(kind: str, jpeg: bytes) -> bytes:
    """Confirmed (registered, consenting) people keep a clear crop; every other face is stored as a mosaic."""
    if kind == "confirmed" or not jpeg:
        return jpeg
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return b""
    h, w = img.shape[:2]
    small = cv2.resize(img, (max(2, w // PIXELATE_BLOCK), max(2, h // PIXELATE_BLOCK)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST), [cv2.IMWRITE_JPEG_QUALITY, 80])
    return buf.tobytes() if ok else b""


def boxes_json(rec: Rec, start: float, end: float, pad: float) -> str:
    return json.dumps([list(s) for s in rec.samples if start - pad <= s[0] <= end + pad], separators=(",", ":"))


def _finding(rec: Rec, need: int) -> Optional[dict]:
    """One followed face -> a finding, or None when it was too brief to report. Fixed wording; no identity unless confirmed."""
    base = dict(start_s=rec.first_s, end_s=rec.last_s, frames=rec.frames, usable_frames=rec.usable)
    if len(rec.confirmed) == 1:
        sid = next(iter(rec.confirmed))
        a, b = rec.span[sid]
        return {**base, "kind": "confirmed", "student_id": sid, "start_s": a, "end_s": b, "matched_frames": rec.matches[sid],
                "best_similarity": round(rec.best[sid], 4), "note": ""}
    if len(rec.confirmed) > 1:
        return {**base, "kind": "uncertain", "note": "Two different registered people matched the same followed face; no identity is claimed."}
    if rec.matches:
        n = max(rec.matches.values())
        return {**base, "kind": "uncertain", "note": f"A possible match was seen in {n} of {need} frames needed; not confirmed, so no identity is claimed."}
    if rec.ambiguous:
        return {**base, "kind": "uncertain", "note": "More than one registered person looked similar; no identity is claimed."}
    if rec.usable >= need:
        return {**base, "kind": "unknown", "note": ""}
    if rec.frames >= 2:
        why = ", ".join(sorted({face.REASONS.get(r, r).rstrip(".").lower() for r in rec.reasons})) or "picture quality"
        return {**base, "kind": "uncertain", "note": f"A face was seen but was not clear enough to compare ({why})."}
    return None


# ---------------------------------------------------------------- where finished faces go
class Sink:
    """Receives each followed face as soon as it has left the picture and stores its finding. With scope="registered" only confirmed
    (registered, eligible) people are stored; every other face is only counted, so a week of footage cannot flood the database."""

    def __init__(self, db, job: VideoJob, need: int, count: int = 0):
        self.db, self.job, self.need, self.count, self.note = db, job, need, count, ""

    def add(self, rec: Rec) -> None:
        job = self.job
        job.faces_seen += 1
        f = _finding(rec, self.need)
        if f is None:
            job.brief_ignored += 1
        elif job.scope == "registered" and f["kind"] != "confirmed":
            if f["kind"] == "unknown":
                job.unknown_seen += 1
            else:
                job.uncertain_seen += 1
        elif self.count >= MAX_FINDINGS:
            self.note = f"Only the first {MAX_FINDINGS} findings are listed; later ones were counted but not stored."
        else:
            row = VideoFinding(job_id=job.id, boxes=boxes_json(rec, f["start_s"], f["end_s"], job.interval_s * 1.5), **f)
            self.db.add(row)
            self.db.flush()  # the id names the thumbnail file
            data = thumb_for(row.kind, rec.crop[1])
            if data:
                try:
                    videostore.write_thumb(job.organization_id, job.id, row.id, data)
                    row.has_thumb = True
                except OSError as e:  # a thumbnail is a convenience; never fail the analysis for it
                    log.warning("thumbnail not written: %s", type(e).__name__)
            self.count += 1
        _forget_one(rec)


def _forget_one(r: Rec) -> None:
    r.track.vec = None  # embeddings never outlive the job
    r.crop = (-1.0, b"")  # nor do the crops held in memory (the stored thumbnails are separate, encrypted files)


def _forget(recs: dict) -> None:
    for r in recs.values():
        _forget_one(r)


# ---------------------------------------------------------------- checkpoints
def _tracker_state(tracker: facetrack.Tracker) -> list[dict]:
    return [{"id": t.id, "box": list(t.box), "last": t.last, "first": t.first, "candidate": t.candidate, "votes": t.votes, "best": t.best,
             "usable": t.usable, "seen": t.seen, "confirmed": t.confirmed} for t in tracker.tracks.get(0, [])]  # no embedding (vec) is saved


def _restore(state: dict, gap: float):
    tracker = facetrack.Tracker(gap=lambda: gap, clock=lambda: 0.0)
    tracks = {d["id"]: facetrack.Track(id=d["id"], cam=0, box=tuple(d["box"]), last=d["last"], first=d["first"], vec=None, candidate=d["candidate"],
                                       votes=d["votes"], best=d["best"], usable=d["usable"], seen=d["seen"], confirmed=d["confirmed"]) for d in state["tracks"]}
    tracker.tracks[0] = sorted(tracks.values(), key=lambda t: t.last)
    recs: dict[int, Rec] = {}
    for d in state["recs"]:
        tr = tracks.get(d["track"]) or facetrack.Track(id=d["track"], cam=0, box=(0, 0, 1, 1), last=d["last_s"], first=d["first_s"])
        tracks.setdefault(tr.id, tr)
        recs[tr.id] = Rec.from_state(d, tr)
    tracker.ids = itertools.count(max(tracks, default=0) + 1)  # new faces never reuse an id that a restored face has
    return tracker, recs


def _stored(db, job: VideoJob) -> list:
    """The findings stored for this job right now. (job.findings is a cache loaded when the run began and would miss rows stored since.)"""
    return list(db.scalars(select(VideoFinding).where(VideoFinding.job_id == job.id)))


def _load_resume(db, job: VideoJob) -> Optional[dict]:
    """The checkpoint to continue from, with the job put back exactly as it was when it was saved; None = start from the beginning
    (and anything a previous, unfinished run left behind is removed so nothing is counted twice)."""
    state = None
    raw = videostore.read_ckpt(job.organization_id, job.id) if job.resume_frame > 0 else None
    if raw:
        try:
            d = json.loads(raw)
            if d.get("v") == CKPT_VERSION and d.get("job") == job.id and d.get("interval") == job.interval_s and d.get("scope") == job.scope:
                state = d
        except ValueError:
            state = None
    if state:
        for f in _stored(db, job):  # findings stored after the checkpoint were stored by the run that was interrupted: they are made again
            if f.id > state["max_finding_id"]:
                videostore.delete_thumb(job.organization_id, job.id, f.id)
                db.delete(f)
        c = state["counters"]
        job.faces_seen, job.brief_ignored, job.unknown_seen, job.uncertain_seen = c["faces_seen"], c["brief_ignored"], c["unknown_seen"], c["uncertain_seen"]
        job.frames_done = state["sampled"]
        db.flush()
        return state
    for f in _stored(db, job):
        db.delete(f)
    videostore.delete_thumbs(job.organization_id, job.id)
    videostore.delete_ckpt(job.organization_id, job.id)
    job.faces_seen = job.brief_ignored = job.unknown_seen = job.uncertain_seen = job.resume_frame = job.frames_done = 0
    job.checkpoint_at = None
    db.flush()
    return None


# ---------------------------------------------------------------- the job
def run_job(job_id: int, org_id: int, engine: Optional[face.FaceEngine] = None, pace: bool = True,
            sleep: Callable[[float], None] = time.sleep) -> str:
    """Analyse job `job_id` (already marked "running" by the manager). Returns the final status."""
    engine = engine or face.get_engine()
    with session_factory(org_id=org_id) as db:
        job = db.get(VideoJob, job_id)
        if job is None or job.status != "running":
            return "ignored"
        try:
            return _run(db, job, engine, pace, sleep)
        except Exception as e:  # noqa: BLE001 - never log frames or embeddings; the type only
            log.warning("video job %s failed: %s", job_id, type(e).__name__)
            db.rollback()
            job = db.get(VideoJob, job_id)
            job.status, job.finished_at = "failed", utcnow()
            job.error = f"The analysis stopped because of an internal error ({type(e).__name__})." + (" Its position was saved: press Resume." if job.resume_frame else "")
            audit.log(db, "system", "", f"video analysis failed (job {job_id})", None, type(e).__name__)
            return "failed"


def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def preflight(job: VideoJob) -> Optional[str]:
    """Why this video cannot be analysed safely right now (None = go). Checks that the file is complete and really on this computer,
    and that the disk has room for the analysis's own files."""
    state = videostore.file_state(job.organization_id, job.stored_name, job.size_bytes)
    if state != "ok":
        return videostore.STATE_TEXT[state] + (" Restart the analysis once the sync has finished." if state == "incomplete" else "")
    free = videostore.free_bytes()
    if free < settings.video_min_free_bytes:
        return (f"Only {_gb(free)} of disk space is free on this computer, and at least {_gb(settings.video_min_free_bytes)} must remain for "
                "thumbnails, saved positions and the database. Free some space, then press Resume or Restart.")
    return None


def _run(db, job: VideoJob, engine: face.FaceEngine, pace: bool, sleep) -> str:
    org = job.organization_id
    path = videostore.video_path(org, job.stored_name)
    problem = preflight(job)
    if problem:  # a half-synced, online-only, missing file or a full disk must never be analysed as if all were well
        job.status, job.finished_at, job.error = "failed", utcnow(), problem
        audit.log(db, "system", "", f"video analysis not started: {problem[:60]} (job {job.id})", None, "")
        return "failed"
    if not engine.available:
        raise RuntimeError("face models are not installed")
    props = probe_file(path)
    job.fps, job.duration_s, job.width, job.height, job.codec = props["fps"], props["duration_s"], props["width"], props["height"], props["codec"]
    templates = eligible_templates(db, job.branch_id)
    need = max(1, settings.match_confirm_frames)
    state = _load_resume(db, job)
    sink = Sink(db, job, need, count=state["counters"]["stored"] if state else 0)
    if state:
        log.info("video job %s resumes at frame %s", job.id, state["idx"])
    db.commit()

    def save(idx: int, t: float, sampled: int, tracker: facetrack.Tracker, recs: dict) -> None:
        db.commit()  # the findings and counters first, then the file that says where they end
        top = db.scalar(select(func.max(VideoFinding.id)).where(VideoFinding.job_id == job.id)) or 0
        snap = {"v": CKPT_VERSION, "job": job.id, "interval": job.interval_s, "scope": job.scope, "idx": idx, "t": t, "sampled": sampled, "max_finding_id": top,
                "counters": {"faces_seen": job.faces_seen, "brief_ignored": job.brief_ignored, "unknown_seen": job.unknown_seen,
                             "uncertain_seen": job.uncertain_seen, "stored": sink.count},
                "tracks": _tracker_state(tracker), "recs": [r.to_state() for r in recs.values()]}
        videostore.write_ckpt(org, job.id, json.dumps(snap, separators=(",", ":")).encode("utf-8"))
        job.resume_frame, job.checkpoint_at = idx, utcnow()
        db.commit()
        free = videostore.free_bytes()
        if free < settings.video_min_free_bytes // 5:
            raise Paused(f"The disk is almost full ({_gb(free)} free), so the analysis paused and saved its position. "
                         "Free some space, then press Resume: nothing is lost.")
        if videostore.file_state(org, job.stored_name, job.size_bytes) != "ok":
            raise Paused("The video file changed or is no longer complete here (Dropbox may be syncing it), so the analysis paused and saved its position. "
                         "When the file is complete, press Resume.")

    try:
        recs, sampled, cancelled = _scan(db, job, engine, pace, sleep, path, props, templates, need, "analysis", sink=sink, resume=state, save=save)
    except Paused as p:
        job.status, job.finished_at, job.error = "interrupted", utcnow(), str(p)
        audit.log(db, "system", "", f"video analysis paused (job {job.id})", None, str(p)[:120])
        return "interrupted"
    db.refresh(job, _STATUS_COLUMNS)
    if cancelled or job.cancel_requested or job.status != "running":
        job.status, job.finished_at, job.error, job.resume_frame = "cancelled", utcnow(), "", 0
        for stale in _stored(db, job):
            db.delete(stale)
        videostore.delete_thumbs(org, job.id)
        videostore.delete_ckpt(org, job.id)
        audit.log(db, "system", "", f"video analysis cancelled (job {job.id})", None, "")
        _forget(recs)
        return "cancelled"
    for rec in sorted(recs.values(), key=lambda r: r.first_s):  # the faces still in view when the video ended
        sink.add(rec)
    db.flush()
    kinds = Counter(db.scalars(select(VideoFinding.kind).where(VideoFinding.job_id == job.id)))
    job.status, job.progress, job.frames_done, job.finished_at, job.resume_frame, job.checkpoint_at = "done", 1.0, sampled, utcnow(), 0, None
    job.error = sink.note
    videostore.delete_ckpt(org, job.id)
    audit.log(db, "system", "", f"video analysis finished (job {job.id})", None,
              f"confirmed={kinds['confirmed']} uncertain={kinds['uncertain']} unknown={kinds['unknown']} frames={sampled} resumed={job.resumed}")
    return "done"


def _expire(recs: dict, t: float, gap: float, sink) -> None:
    """A face not seen for `gap` seconds has left the picture (the tracker has dropped it too): store its finding and forget it."""
    for tid in [k for k, r in recs.items() if t - r.last_s >= gap]:
        sink.add(recs.pop(tid))


def _scan(db, job: VideoJob, engine, pace: bool, sleep, path, props: dict, templates, need: int, mode: str,
          sink=None, resume: Optional[dict] = None, save=None):
    """Read the video at the job's interval, follow every face and hand each finished face to `sink`. Used by a full analysis and by
    thumbnail creation alike, so both see the video the same way. Returns (faces still in view at the end, frames analysed, stopped early)."""
    interval, fps, total = job.interval_s, props["fps"], props["frames"]
    step = max(1, round(interval * fps))
    gap = max(3.0, 6 * interval)
    tracker = facetrack.Tracker(gap=lambda: gap, clock=lambda: 0.0)
    recs: dict[int, Rec] = {}
    idx, last_t, sampled = -1, 0.0, 0
    if resume:
        tracker, recs = _restore(resume, gap)
        idx, last_t, sampled = resume["idx"], resume["t"], resume["sampled"]
    cap = cv2.VideoCapture(str(path))
    if resume:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx + 1)
    began = last_report = last_ckpt = time.monotonic()
    sampled0, cancelled = sampled, False
    try:
        while True:
            if not cap.grab():
                break
            idx += 1
            if idx % step:
                continue
            ok, frame = cap.retrieve()
            if not ok or frame is None:
                continue
            ms = cap.get(cv2.CAP_PROP_POS_MSEC)
            t = max(last_t, ms / 1000.0 if ms > 0 else idx / fps)  # the video's own clock (never the wall clock)
            last_t = t
            if t > settings.video_max_seconds + 60:
                raise RuntimeError("the video is longer than its header says")
            t0 = time.monotonic()
            _frame(engine, tracker, recs, frame, t, templates, need)
            sampled += 1
            if sink is not None:
                _expire(recs, t, gap, sink)
            if pace and settings.video_duty < 1.0:  # leave the CPU to the live cameras
                sleep((time.monotonic() - t0) * (1.0 / settings.video_duty - 1.0))
            now = time.monotonic()
            if now - last_report >= PROGRESS_EVERY_S:
                last_report = now
                db.refresh(job, _STATUS_COLUMNS)  # only these: refreshing the whole job also reloads its findings and would drop unflushed edits
                if mode == "analysis":
                    if job.cancel_requested or job.status != "running":
                        cancelled = True
                        break
                    job.progress, job.frames_done, job.heartbeat_at = min(0.99, idx / max(total, 1)), sampled, utcnow()
                    job.speed_fps = (sampled - sampled0) / max(now - began, 1e-6)
                    if save is not None and now - last_ckpt >= settings.video_checkpoint_s:
                        last_ckpt = now
                        save(idx, t, sampled, tracker, recs)  # commits
                        continue
                else:  # thumbnail creation: the finished job's own fields are left alone
                    if job.thumbs_state != "running":
                        cancelled = True
                        break
                    job.thumbs_progress, job.heartbeat_at = min(0.99, idx / max(total, 1)), utcnow()
                db.commit()
    finally:
        cap.release()
    return recs, sampled, cancelled


def _remember_face(rec: Rec, frame, a, t: float) -> None:
    """Where the face was (as fractions of the frame, so it fits the video at any size) and the clearest crop seen so far."""
    h, w = frame.shape[:2]
    if a.box is None:
        return
    if len(rec.samples) < MAX_SAMPLES:
        x, y, bw, bh = a.box
        x0, y0 = min(max(x, 0), w), min(max(y, 0), h)
        rec.samples.append((round(t, 2), round(x0 / w, 4), round(y0 / h, 4),
                            round(min(bw, w - x0) / w, 4), round(min(bh, h - y0) / h, 4)))
    quality = (1.0 if a.ok else 0.0) + float(a.det_score or 0.0)  # a usable frame always beats an unusable one
    if quality > rec.crop[0]:
        jpeg = face_crop(frame, a.box)
        if jpeg:
            rec.crop = (quality, jpeg)


def _frame(engine, tracker, recs, frame, t: float, templates, need: int) -> None:
    analyses = engine.analyze_all(frame)
    tracks = tracker.assign(0, analyses, t)
    for a, tr in zip(analyses, tracks):
        if tr is None:
            continue
        rec = recs.get(tr.id)
        if rec is None:
            rec = recs[tr.id] = Rec(track=tr, first_s=t, last_s=t)
        rec.last_s, rec.frames = t, rec.frames + 1
        _remember_face(rec, frame, a, t)
        if not a.ok:
            rec.reasons[a.reason or "unusable"] += 1
            continue
        rec.usable += 1
        if not templates:
            continue
        m = face.match(a.feature, templates, settings.similarity_threshold, settings.match_margin)  # the approved threshold, unchanged
        if m.ambiguous:
            rec.ambiguous += 1
        if m.student_id is None:
            continue
        sid = m.student_id
        rec.matches[sid] = rec.matches.get(sid, 0) + 1
        rec.best[sid] = max(rec.best.get(sid, 0.0), m.best_score)
        lo, hi = rec.span.get(sid, (t, t))
        rec.span[sid] = (min(lo, t), max(hi, t))
        if tracker.vote(tr, sid, m.best_score) >= need:  # agreeing frames in THIS face's track
            tracker.confirm(tr, sid)
            rec.confirmed.add(sid)


# ---------------------------------------------------------------- thumbnails for a finished job (findings are never changed)
def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


class ThumbSink:
    """Matches each finished face to an existing finding that lacks its picture and fills the picture in. A face that matches no
    pending finding is simply forgotten, so memory stays bounded however long the recording is."""

    def __init__(self, db, job: VideoJob, pending: list):
        self.db, self.job, self.pending, self.made = db, job, list(pending), 0

    def add(self, rec: Rec) -> None:
        best, best_ov = None, 0.0
        for f in self.pending:
            if f.kind == "confirmed" and (f.student_id is None or f.student_id not in rec.matches):
                continue  # never attach a face to a registered person it was not matched to
            ov = _overlap(f.start_s, f.end_s, rec.first_s, rec.last_s)
            shortest = max(min(f.end_s - f.start_s, rec.last_s - rec.first_s), 0.01)
            near = rec.first_s <= f.end_s and rec.last_s >= f.start_s
            if not near or (ov < 0.5 * shortest and (f.end_s - f.start_s) > 0.01 and (rec.last_s - rec.first_s) > 0.01):
                continue
            if ov + 1e-6 > best_ov:
                best, best_ov = f, ov + 1e-6
        if best is not None:
            self.pending.remove(best)
            data = thumb_for(best.kind, rec.crop[1])  # the finding's own kind decides: clear for a confirmed person, a mosaic for everyone else
            if not best.boxes:
                best.boxes = boxes_json(rec, best.start_s, best.end_s, self.job.interval_s * 1.5)
            if data and not best.has_thumb:
                videostore.write_thumb(self.job.organization_id, self.job.id, best.id, data)
                best.has_thumb = True
            self.made += 1
            self.db.flush()  # written now, so nothing later can discard it
        _forget_one(rec)


def refresh_thumbs(job_id: int, org_id: int, engine: Optional[face.FaceEngine] = None, pace: bool = True,
                   sleep: Callable[[float], None] = time.sleep) -> str:
    """Create the missing face boxes and thumbnails of a FINISHED analysis from its original video. The findings are not touched:
    no row is deleted or replaced, and identity, kind, times, scores and reviews stay exactly as they were. Only the empty `boxes`
    and `has_thumb` of findings that lack them are filled in, and a finding whose face cannot be found again is left as it was."""
    engine = engine or face.get_engine()
    with session_factory(org_id=org_id) as db:
        job = db.get(VideoJob, job_id)
        if job is None or job.status != "done" or job.thumbs_state != "running":
            return "ignored"
        try:
            return _refresh(db, job, engine, pace, sleep)
        except Exception as e:  # noqa: BLE001 - the type only, never frames or embeddings
            log.warning("thumbnail creation for job %s failed: %s", job_id, type(e).__name__)
            db.rollback()
            job = db.get(VideoJob, job_id)
            job.thumbs_state, job.thumbs_note = "failed", f"Creating thumbnails stopped because of an internal error ({type(e).__name__}). The findings are unchanged."
            audit.log(db, "system", "", f"video thumbnails failed (job {job_id})", None, type(e).__name__)
            return "failed"


def _refresh(db, job: VideoJob, engine, pace: bool, sleep) -> str:
    state = videostore.file_state(job.organization_id, job.stored_name, job.size_bytes)
    if state != "ok":
        job.thumbs_state = "failed"
        job.thumbs_note = videostore.STATE_TEXT[state] + (" Try again once the sync has finished." if state == "incomplete" else "")
        audit.log(db, "system", "", f"video thumbnails not started: file {state} (job {job.id})", None, "")
        return "failed"
    if not engine.available:
        raise RuntimeError("face models are not installed")
    path = videostore.video_path(job.organization_id, job.stored_name)
    props = probe_file(path)
    if not job.codec:
        job.codec = props["codec"]
    findings = [f for f in job.findings if not (f.has_thumb and f.boxes)]
    if not findings:
        job.thumbs_state, job.thumbs_note, job.thumbs_progress = "", "Every finding already has its face box and thumbnail.", 1.0
        audit.log(db, "system", "", f"video thumbnails: nothing missing (job {job.id})", None, "")
        return "done"
    templates = eligible_templates(db, job.branch_id)
    need = max(1, settings.match_confirm_frames)
    sink = ThumbSink(db, job, findings)
    recs, sampled, stopped = _scan(db, job, engine, pace, sleep, path, props, templates, need, "thumbs", sink=sink)
    db.refresh(job, _STATUS_COLUMNS)
    if stopped or job.thumbs_state != "running":
        job.thumbs_state, job.thumbs_note = "", "Creating thumbnails was stopped. The findings are unchanged."
        _forget(recs)
        return "done"
    for rec in sorted(recs.values(), key=lambda r: r.first_s):
        sink.add(rec)
    made, left, total = sink.made, len(sink.pending), len(job.findings)
    job.thumbs_state, job.thumbs_progress = "", 1.0
    job.thumbs_note = f"Created face boxes and thumbnails for {made} of {len(findings)} findings that lacked them." + (
        f" {left} could not be found again in the video and were left as they were." if left else "") + " The findings themselves were not changed."
    audit.log(db, "system", "", f"video thumbnails created (job {job.id})", None, f"created={made} left={left} findings={total} frames={sampled}")
    return "done"
