"""Long recordings: findings stored as faces finish, checkpoints, resume after an interruption, bounded memory, disk and sync safety.

SIMULATED with generated MP4s of a few minutes. They prove the mechanisms (an analysis killed half-way and resumed gives exactly the
findings of one that ran straight through, memory holds only the faces in view, a full disk pauses instead of losing work). They do
NOT prove a 168-hour recording: that has never been run, and its duration is estimated, not measured.
"""
import json

import numpy as np
import pytest
from sqlalchemy import select, update

from app import db as dbm
from app import facetrack, videoanalysis, videojobs, videostore
from app.config import settings
from app.db import VideoFinding, VideoJob
from test_video_investigation import (confirm_two, enroll, make_video, photos, upload)  # noqa: F401
from test_motion_recognition import head, paste  # noqa: F401


class Crash(BaseException):
    """Not an Exception: nothing in the analysis catches it, like a killed process. Uncommitted work is lost."""


@pytest.fixture(autouse=True)
def fast_checkpoints(monkeypatch):
    monkeypatch.setattr(videoanalysis, "PROGRESS_EVERY_S", 0.0)  # look at progress, and save a checkpoint, after every sampled frame
    monkeypatch.setattr(settings, "video_checkpoint_s", 0.0)
    monkeypatch.setattr(settings, "video_duty", 0.5)  # pacing on, so the test's sleep hook runs after every frame
    monkeypatch.setattr(settings, "min_face_px", 20)
    monkeypatch.setattr(settings, "min_sharpness", 0)


SIZE = (640, 360)


def scenes(photos):
    """Lena (registered) 5-20 s, someone unregistered 30-45 s, Lena again 60-70 s. Each is cropped around the face so it sits in the frame."""
    l, lp = head(photos["lena"][0])
    m, mp = head(photos["messi"][0])
    return [(l, lp, 320, 180, 110, 5.0, 20.0), (m, mp, 320, 180, 110, 30.0, 45.0), (l, lp, 320, 180, 110, 60.0, 70.0)]


def make_job(client, lena, photos, tmp_path, scope="all", interval=1.0, seconds=80, scene_list=None):
    enroll(client, "DEMO-1001", lena)
    data = make_video(tmp_path, scene_list or scenes(photos), seconds=seconds, size=SIZE)
    jid = upload(client, data, interval_s=interval).json()["id"]
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(scope=scope))
        s.commit()
    return jid


def set_running(jid):
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="running", cancel_requested=False))
        s.commit()


def run_direct(jid, crash_after=None):
    """Run the analysis; with crash_after=N the 'process dies' after N sampled frames."""
    set_running(jid)
    n = {"k": 0}

    def hook(_):
        n["k"] += 1
        if crash_after is not None and n["k"] >= crash_after:
            raise Crash()
    try:
        return videoanalysis.run_job(jid, 1, pace=True, sleep=hook)
    except Crash:
        return "crashed"


def fingerprint(jid):
    with dbm.session_factory(system=True) as s:
        rows = s.scalars(select(VideoFinding).where(VideoFinding.job_id == jid).order_by(VideoFinding.start_s)).all()
        job = s.get(VideoJob, jid)
        return ([(f.kind, f.student_id, round(f.start_s, 2), round(f.end_s, 2), f.frames, f.usable_frames, f.matched_frames,
                  None if f.best_similarity is None else round(f.best_similarity, 3), f.has_thumb) for f in rows],
                (job.faces_seen, job.brief_ignored, job.unknown_seen, job.uncertain_seen))


def job_row(jid):
    with dbm.session_factory(system=True) as s:
        return s.get(VideoJob, jid)


# ---------------------------------------------------------------- the central claim
@pytest.mark.parametrize("crash_after", [12, 33, 38, 65])  # while nobody is in view / inside the 2nd appearance / just after it / inside the 3rd
def test_an_analysis_killed_half_way_and_resumed_gives_exactly_the_findings_of_an_uninterrupted_one(client, lena, photos, tmp_path, crash_after):
    straight = make_job(client, lena, photos, tmp_path)
    assert run_direct(straight) == "done"
    want = fingerprint(straight)
    assert len(want[0]) >= 3  # the three appearances were found

    broken = make_job(client, lena, photos, tmp_path)
    assert run_direct(broken, crash_after=crash_after) == "crashed"
    assert job_row(broken).status == "running" and job_row(broken).resume_frame > 0  # it saved its position before dying
    assert run_direct(broken) == "done"  # resumed from the checkpoint, not from the start
    assert fingerprint(broken) == want
    assert job_row(broken).progress == 1.0 and job_row(broken).frames_done == job_row(straight).frames_done


def test_findings_are_stored_while_the_analysis_runs_not_only_at_the_end(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    assert run_direct(jid, crash_after=36) == "crashed"  # the 1st appearance (5-20 s) is over; the 2nd (30-45 s) is still in view
    kinds = [f[0] for f in fingerprint(jid)[0]]
    assert kinds == ["confirmed"]  # already stored, long before the end of the video


def test_the_checkpoint_is_encrypted_holds_no_embedding_and_is_deleted_when_the_job_ends(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    assert run_direct(jid, crash_after=36) == "crashed"
    path = videostore.ckpt_path(1, jid)
    raw = path.read_bytes()
    assert raw.startswith(b"gAAAA") and b"tracks" not in raw  # a Fernet token, not readable JSON
    state = json.loads(videostore.read_ckpt(1, jid))
    text = json.dumps(state)
    assert state["v"] == 1 and state["idx"] > 0 and state["recs"], "the face in view is part of the checkpoint"
    assert '"vec"' not in text and "embedding" not in text and "feature" not in text  # no biometric vector, ever
    assert all(set(t) == {"id", "box", "last", "first", "candidate", "votes", "best", "usable", "seen", "confirmed"} for t in state["tracks"])
    assert len(raw) < 400_000  # positions, counts and one small crop per face: not video
    assert run_direct(jid) == "done"
    assert not path.exists() and not list(path.parent.glob("*"))  # nothing left behind
    assert job_row(jid).resume_frame == 0 and job_row(jid).checkpoint_at is None


def test_findings_stored_after_the_last_checkpoint_are_not_counted_twice(client, lena, photos, tmp_path):
    straight = make_job(client, lena, photos, tmp_path)
    run_direct(straight)
    want = fingerprint(straight)
    jid = make_job(client, lena, photos, tmp_path)
    assert run_direct(jid, crash_after=12) == "crashed"
    with dbm.session_factory(system=True) as s:  # the run had stored something after its last checkpoint before it died
        s.add(VideoFinding(job_id=jid, kind="unknown", start_s=1.0, end_s=2.0, frames=3, organization_id=1))
        s.commit()
    assert run_direct(jid) == "done"
    assert fingerprint(jid) == want  # the stray row is gone, and nothing else was disturbed


def test_a_missing_damaged_or_mismatched_checkpoint_means_start_again_never_a_mixed_up_result(client, lena, photos, tmp_path):
    straight = make_job(client, lena, photos, tmp_path)
    run_direct(straight)
    want = fingerprint(straight)
    # 1. the checkpoint file is gone (e.g. not synced yet)
    a = make_job(client, lena, photos, tmp_path)
    run_direct(a, crash_after=40)
    videostore.ckpt_path(1, a).unlink()
    assert run_direct(a) == "done" and fingerprint(a) == want
    # 2. the checkpoint file is damaged
    b = make_job(client, lena, photos, tmp_path)
    run_direct(b, crash_after=40)
    videostore.ckpt_path(1, b).write_bytes(b"half a file")
    assert run_direct(b) == "done" and fingerprint(b) == want
    # 3. it belongs to different settings (the sampling interval was changed): never continued
    c = make_job(client, lena, photos, tmp_path)
    run_direct(c, crash_after=40)
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == c).values(interval_s=0.5))
        s.commit()
    assert run_direct(c) == "done" and fingerprint(c)[0] != [] and job_row(c).interval_s == 0.5


def test_cancelling_removes_the_findings_thumbnails_and_checkpoint(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    n = {"k": 0}

    def hook(_):
        n["k"] += 1
        if n["k"] == 40:
            assert client.post(f"/api/investigations/{jid}/cancel").status_code == 200
    set_running(jid)
    assert videoanalysis.run_job(jid, 1, pace=True, sleep=hook) == "cancelled"
    assert fingerprint(jid)[0] == [] and not videostore.ckpt_path(1, jid).exists() and not videostore.thumb_dir(1, jid).exists()
    assert job_row(jid).resume_frame == 0


# ---------------------------------------------------------------- memory stays bounded however long the video is
def test_memory_holds_only_the_faces_in_view_not_everything_seen_so_far(client, lena, photos, tmp_path, monkeypatch):
    l, lp = head(photos["lena"][0])
    many = [(l, lp, 320, 180, 110, 4.0 + 10 * i, 6.0 + 10 * i) for i in range(14)]  # 14 separate 2-second appearances, 8 s apart (longer than the 6 s join gap)
    jid = make_job(client, lena, photos, tmp_path, scene_list=many, seconds=150)
    open_faces = []
    real = videoanalysis._expire

    def spy(recs, t, gap, sink):
        real(recs, t, gap, sink)
        open_faces.append(len(recs))
    monkeypatch.setattr(videoanalysis, "_expire", spy)
    assert run_direct(jid) == "done"
    assert max(open_faces) <= 2  # never more than the face(s) currently in view, although 14 were seen in total
    f, counters = fingerprint(jid)
    assert len([x for x in f if x[0] == "confirmed"]) == 14 and counters[0] == 14  # every one of them was still found and stored


# ---------------------------------------------------------------- a full disk or a changing file pauses safely
def test_a_nearly_full_disk_pauses_the_analysis_with_its_position_saved_and_it_resumes_to_the_same_result(client, lena, photos, tmp_path, monkeypatch):
    straight = make_job(client, lena, photos, tmp_path)
    run_direct(straight)
    want = fingerprint(straight)
    jid = make_job(client, lena, photos, tmp_path)
    real_free = videostore.free_bytes
    calls = {"n": 0}

    def free():
        calls["n"] += 1
        return 100 * 1024 ** 2 if calls["n"] >= 25 else real_free()  # the disk fills up part-way through
    monkeypatch.setattr(videostore, "free_bytes", free)
    assert run_direct(jid) == "interrupted"
    j = job_row(jid)
    assert j.status == "interrupted" and "disk is almost full" in j.error and "press Resume" in j.error and j.resume_frame > 0
    monkeypatch.setattr(videostore, "free_bytes", real_free)  # space was freed
    assert run_direct(jid) == "done" and fingerprint(jid) == want


def test_a_changed_or_half_synced_file_pauses_the_analysis_instead_of_reading_it(client, lena, photos, tmp_path, monkeypatch):
    jid = make_job(client, lena, photos, tmp_path)
    states = iter(["ok"] * 3)
    real = videostore.file_state
    seen = {"n": 0}

    def state(org, name, size):
        seen["n"] += 1
        return real(org, name, size) if seen["n"] <= 3 else "incomplete"  # Dropbox replaces the file under the running job
    monkeypatch.setattr(videostore, "file_state", state)
    assert run_direct(jid) == "interrupted"
    assert "changed or is no longer complete" in job_row(jid).error and "press Resume" in job_row(jid).error


def test_the_analysis_does_not_start_on_a_full_disk_or_an_online_only_file(client, lena, photos, tmp_path, monkeypatch):
    jid = make_job(client, lena, photos, tmp_path)
    real_free = videostore.free_bytes
    monkeypatch.setattr(videostore, "free_bytes", lambda: 1024 ** 3)  # 1 GB free, 5 GB must remain
    assert run_direct(jid) == "failed"
    assert "Only 1.0 GB of disk space is free" in job_row(jid).error and "at least 5.0 GB must remain" in job_row(jid).error
    monkeypatch.setattr(videostore, "free_bytes", real_free)
    monkeypatch.setattr(videostore, "_online_only", lambda st: True)  # a Dropbox online-only placeholder
    assert run_direct(jid) == "failed" and "online-only in Dropbox" in job_row(jid).error and "Make available offline" in job_row(jid).error


# ---------------------------------------------------------------- registered people only
def test_registered_only_scope_stores_confirmed_people_and_counts_the_rest_without_storing_them(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path, scope="registered")
    assert run_direct(jid) == "done"
    f, (faces, brief, unknown, uncertain) = fingerprint(jid)
    assert [x[0] for x in f] == ["confirmed", "confirmed"]  # Lena twice; the unregistered person (30-45 s) is not stored
    assert faces == 3 and unknown == 1 and uncertain == 0  # but was seen and counted: nothing is hidden, nothing is invented
    assert all(x[8] for x in f)  # every stored finding has its real face thumbnail
    assert len(list(videostore.thumb_dir(1, jid).glob("*.thumb"))) == 2  # and no picture of the unregistered person exists anywhere


def test_all_scope_still_keeps_the_unknown_face_exactly_as_before(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path, scope="all")
    run_direct(jid)
    assert sorted(x[0] for x in fingerprint(jid)[0]) == ["confirmed", "confirmed", "unknown"]


# ---------------------------------------------------------------- restored tracking
def test_a_restored_tracker_never_reuses_a_face_id(client, lena, photos, tmp_path):
    state = {"tracks": [{"id": 7, "box": [1, 2, 3, 4], "last": 5.0, "first": 1.0, "candidate": None, "votes": 0, "best": 0.0, "usable": 2, "seen": 3, "confirmed": None}],
             "recs": []}
    tracker, recs = videoanalysis._restore(state, 3.0)
    assert [t.id for t in tracker.tracks[0]] == [7] and next(tracker.ids) == 8
    assert tracker.tracks[0][0].vec is None  # no embedding comes back from a checkpoint
