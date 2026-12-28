"""Creating the missing face boxes and thumbnails of an ALREADY finished analysis, from its original video.

The rule these tests protect: the findings themselves (who, when, how similar, what a reviewer decided) are never changed, nothing is
deleted, and nothing is guessed. SIMULATED videos (generated MP4s from the test photos), not real footage.
"""
import shutil
import subprocess
import sys
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app import db as dbm
from app import face, videoanalysis, videojobs, videostore
from app.config import settings
from app.db import Event, NotificationLog, VideoFinding, VideoJob
from app.main import app
from conftest import sign_in_as
from test_video_investigation import (confirm_two, enroll, lane, make_video, photos, upload)  # noqa: F401
from test_video_results_page import known_and_unknown, decode, sharpness  # noqa: F401

FINDING_COLS = ["id", "job_id", "kind", "student_id", "start_s", "end_s", "frames", "usable_frames", "matched_frames", "best_similarity", "note",
                "review_status", "reviewed_by", "reviewed_at", "review_reason", "organization_id"]
JOB_COLS = ["id", "status", "progress", "original_name", "stored_name", "size_bytes", "branch_id", "purpose", "interval_s", "duration_s", "fps", "width",
            "height", "frames_done", "faces_seen", "brief_ignored", "error", "hold", "video_deleted", "created_at", "finished_at", "created_by"]


class Done:
    def poll(self):
        return 0

    def stop(self):
        pass


def inline_thumbs(job_id, org_id):
    videoanalysis.refresh_thumbs(job_id, org_id, pace=False)
    return Done()


def snapshot(jid):
    with dbm.session_factory(system=True) as s:
        job = s.get(VideoJob, jid)
        return ({c: getattr(job, c) for c in JOB_COLS},
                [{c: getattr(f, c) for c in FINDING_COLS} for f in s.scalars(select(VideoFinding).where(VideoFinding.job_id == jid).order_by(VideoFinding.id))])


def age(jid):
    """Make a finished job look like one analysed before boxes and thumbnails existed."""
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoFinding).where(VideoFinding.job_id == jid).values(boxes="", has_thumb=False))
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(codec=""))
        s.commit()
    shutil.rmtree(videostore.thumb_dir(1, jid), ignore_errors=True)


def request_and_run(client, jid):
    r = client.post(f"/api/investigations/{jid}/thumbnails")
    assert r.status_code == 200, r.text
    videojobs.manager.thumb_launcher = inline_thumbs
    videojobs.manager.tick()
    return client.get(f"/api/investigations/{jid}").json()


def thumb_files(jid):
    return sorted(videostore.thumb_dir(1, jid).glob("*.thumb")) if videostore.thumb_dir(1, jid).exists() else []


@pytest.fixture
def old_job(client, known_and_unknown):
    """A finished job with one confirmed and one unknown finding, a reviewer's decision on the confirmed one, made 'old'."""
    jid, res = known_and_unknown
    fid = lane(res, "confirmed")[0]["id"]
    rev = TestClient(app)
    rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
    assert rev.post(f"/api/investigations/{jid}/findings/{fid}/review", json={"decision": "confirmed", "reason": "Checked against the staff photo"}).status_code == 200
    age(jid)
    return jid


# ---------------------------------------------------------------- the findings are never changed
def test_creating_thumbnails_fills_in_the_missing_pictures_and_changes_nothing_else(client, old_job):
    jid = old_job
    before_job, before_findings = snapshot(jid)
    res = client.get(f"/api/investigations/{jid}/findings").json()
    assert all(f["thumb_url"] is None and f["boxes"] == [] for f in res["findings"])  # the state the screenshot showed
    done = request_and_run(client, jid)
    after_job, after_findings = snapshot(jid)
    assert after_findings == before_findings and after_job == before_job   # every finding column and the job itself are exactly as they were
    assert [f["id"] for f in after_findings] == [f["id"] for f in before_findings]  # same rows: nothing deleted, nothing re-created
    assert done["status"] == "done" and done["counts"] == {"confirmed": 1, "uncertain": 0, "unknown": 1}
    assert done["thumbs"]["state"] == "" and "Created face boxes and thumbnails for 2 of 2" in done["thumbs"]["note"] and "were not changed" in done["thumbs"]["note"]
    new = client.get(f"/api/investigations/{jid}/findings").json()["findings"]
    assert all(f["thumb_url"] and f["boxes"] for f in new)                                     # now every finding has both
    reviewed = next(f for f in new if f["lane"] == "confirmed")["review"]
    assert reviewed["status"] == "confirmed" and reviewed["by"] == "rev" and "staff photo" in reviewed["reason"]  # the reviewer's decision survived


def test_the_new_thumbnails_are_the_real_faces_clear_for_the_registered_person_and_a_mosaic_for_the_unknown_one(client, old_job, photos):
    jid = old_job
    request_and_run(client, jid)
    res = client.get(f"/api/investigations/{jid}/findings").json()
    c, u = lane(res, "confirmed")[0], lane(res, "unknown")[0]
    cimg, uimg = decode(client.get(c["thumb_url"]).content), decode(client.get(u["thumb_url"]).content)
    assert sharpness(cimg) > 3 * sharpness(uimg)
    ref = face.get_engine().analyze(photos["lena"][0]).feature
    big = cv2.resize(cimg, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    a = face.get_engine().analyze_all(big)[0]
    assert a.ok and face.cosine(a.feature, ref) > settings.similarity_threshold  # it IS the enrolled person's face, cropped from the video
    files = thumb_files(jid)
    assert len(files) == 2 and all(p.read_bytes().startswith(b"gAAAA") for p in files)  # encrypted, in the investigation folder


def test_the_boxes_sit_where_the_face_really_is_in_the_video(client, old_job):
    jid = old_job
    request_and_run(client, jid)
    c = lane(client.get(f"/api/investigations/{jid}/findings").json(), "confirmed")[0]
    t, x, y, w, h = c["boxes"][len(c["boxes"]) // 2]
    assert abs((x + w / 2) - 0.5) < 0.06 and abs((y + h / 2) - 0.5) < 0.12 and 0.07 < w < 0.25  # the face was pasted at the centre, ~150 px wide


def test_a_thumbnail_that_already_exists_is_never_overwritten(client, known_and_unknown):
    jid, res = known_and_unknown
    f = lane(res, "confirmed")[0]
    keep = thumb_files(jid)[0] if False else next(p for p in thumb_files(jid) if p.name == f"{f['id']}.thumb")
    original = keep.read_bytes()
    with dbm.session_factory(system=True) as s:  # only the OTHER finding lacks its picture
        s.execute(update(VideoFinding).where(VideoFinding.id != f["id"], VideoFinding.job_id == jid).values(boxes="", has_thumb=False))
        s.commit()
    done = request_and_run(client, jid)
    assert keep.read_bytes() == original  # byte for byte the same file
    assert "1 of 1 findings that lacked them" in done["thumbs"]["note"]


def test_nothing_is_done_when_nothing_is_missing(client, known_and_unknown, monkeypatch):
    jid, _ = known_and_unknown
    monkeypatch.setattr(videoanalysis, "_scan", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the video was read although nothing was missing")))
    done = request_and_run(client, jid)
    assert "already has its face box" in done["thumbs"]["note"]


def test_a_face_that_cannot_be_matched_again_is_left_without_a_thumbnail_never_given_somebody_elses(client, old_job):
    jid = old_job
    other = enroll(client, "DEMO-2001", jpg_of_messi(client))  # a different registered person
    with dbm.session_factory(system=True) as s:  # pretend the old finding named someone who does not appear at that time in the video
        s.execute(update(VideoFinding).where(VideoFinding.job_id == jid, VideoFinding.kind == "confirmed").values(student_id=other["id"]))
        s.commit()
    done = request_and_run(client, jid)
    assert "1 could not be found again in the video and were left as they were" in done["thumbs"]["note"]
    findings = client.get(f"/api/investigations/{jid}/findings").json()["findings"]
    wrong = next(f for f in findings if f["lane"] != "unknown")
    assert wrong["thumb_url"] is None and wrong["boxes"] == []  # no face is attached to a finding it is not the face of
    assert next(f for f in findings if f["lane"] == "unknown")["thumb_url"]  # the other finding still got its own


def jpg_of_messi(client):
    from conftest import FIX
    big = cv2.resize(cv2.imread(str(FIX / "messi5.jpg")), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    return cv2.imencode(".jpg", big)[1].tobytes()


# ---------------------------------------------------------------- who may ask, and when
def test_only_an_administrator_may_ask_and_only_for_a_finished_analysis_with_a_usable_video(client, old_job, tmp_path):
    jid = old_job
    assert TestClient(app).post(f"/api/investigations/{jid}/thumbnails").status_code == 401
    rev = TestClient(app)
    rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
    assert rev.post(f"/api/investigations/{jid}/thumbnails").status_code == 403
    with dbm.session_factory(system=True) as s:
        from app.db import Organization
        s.add(Organization(id=2, name="Other org"))
        s.commit()
    other = TestClient(app)
    sign_in_as(other, "b-admin", "org_admin", 2)
    assert other.post(f"/api/investigations/{jid}/thumbnails").status_code == 404
    # not finished
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(status="running"))
        s.commit()
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 409
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(status="done"))
        s.commit()
    # video file missing / half synced
    f = next(settings.investigation_dir.rglob("*.mp4"))
    data = f.read_bytes()
    f.write_bytes(data[: len(data) // 2])
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 409
    f.unlink()
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 410
    f.write_bytes(data)
    # a second request while one is waiting
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 200
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 409


def test_a_half_synced_video_stops_the_thumbnail_job_with_a_clear_message_and_changes_nothing(client, old_job):
    jid = old_job
    before = snapshot(jid)
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 200
    f = next(settings.investigation_dir.rglob("*.mp4"))
    data = f.read_bytes()
    f.write_bytes(data[: len(data) // 2])  # Dropbox delivers only part of the file between the request and the start
    videojobs.manager.thumb_launcher = inline_thumbs
    videojobs.manager.tick()
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["thumbs"]["state"] == "failed" and "not complete yet" in j["thumbs"]["note"] and j["status"] == "done"
    assert snapshot(jid) == before
    f.write_bytes(data)
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 200  # and it can simply be asked again


def test_a_new_analysis_goes_before_thumbnail_work_and_one_process_runs_at_a_time(client, old_job, photos, tmp_path):
    jid = old_job
    client.post(f"/api/investigations/{jid}/thumbnails")
    src, px = photos["lena"]
    newer = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)).json()["id"]
    started = []

    class Slow:
        def poll(self):
            return None

        def stop(self):
            pass
    videojobs.manager.launcher = lambda j, o: (started.append(("analysis", j)), Slow())[1]
    videojobs.manager.thumb_launcher = lambda j, o: (started.append(("thumbs", j)), Slow())[1]
    videojobs.manager.tick()
    videojobs.manager.tick()
    assert started == [("analysis", newer)]  # the analysis first; the thumbnail work waits behind the running process
    assert client.get(f"/api/investigations/{jid}").json()["thumbs"]["state"] == "queued"


def test_a_crashed_or_restarted_thumbnail_process_is_reported_and_the_findings_stay(client, old_job):
    jid = old_job
    before = snapshot(jid)

    class Crashed:
        def poll(self):
            return -11

        def stop(self):
            pass
    client.post(f"/api/investigations/{jid}/thumbnails")
    videojobs.manager.thumb_launcher = lambda j, o: Crashed()
    videojobs.manager.tick()
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["thumbs"]["state"] == "failed" and "ended unexpectedly" in j["thumbs"]["note"] and j["status"] == "done"
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(thumbs_state="running"))
        s.commit()
    assert videojobs.manager.recover() == 1
    assert "restarted" in client.get(f"/api/investigations/{jid}").json()["thumbs"]["note"]
    assert snapshot(jid) == before


# ---------------------------------------------------------------- the rules that always apply
def test_creating_thumbnails_sends_no_alert_email_or_sms_and_creates_no_events(client, old_job):
    request_and_run(client, old_job)
    with dbm.session_factory(system=True) as s:
        assert s.scalar(select(func.count(Event.id)).where(Event.input_source != "sample")) == 0
        assert s.scalar(select(func.count(NotificationLog.id))) == 0
        from app.db import AuditLog
        text = " | ".join(a.action for a in s.scalars(select(AuditLog)))
    assert "investigation thumbnails requested" in text and "video thumbnails created" in text


def test_consent_withdrawn_still_hides_the_registered_persons_face_after_thumbnails_are_created(client, old_job):
    jid = old_job
    s = next(x for x in client.get("/api/students").json() if x["student_code"] == "DEMO-1001")
    client.put(f"/api/students/{s['id']}", json={"student_code": "DEMO-1001", "full_name": s["full_name"], "branch_id": s["branch"]["id"], "consent_status": "withdrawn"})
    request_and_run(client, jid)
    res = client.get(f"/api/investigations/{jid}/findings").json()
    assert all(f["thumb_url"] is None for f in res["findings"] if f["lane"] != "unknown")  # never served for a person who withdrew
    assert "DEMO-1001" not in str(res) and s["full_name"] not in str(res)


def test_deleting_the_job_removes_the_new_thumbnails_too(client, old_job):
    request_and_run(client, old_job)
    assert len(thumb_files(old_job)) == 2
    assert client.delete(f"/api/investigations/{old_job}").status_code == 200
    assert thumb_files(old_job) == [] and not videostore.thumb_dir(1, old_job).exists()


def test_the_videos_codec_is_recorded_so_a_playback_problem_can_be_explained(client, old_job):
    jid = old_job
    assert client.get(f"/api/investigations/{jid}").json()["codec"] == ""  # an old job: unknown
    request_and_run(client, jid)
    assert client.get(f"/api/investigations/{jid}").json()["codec"] in ("mp4v", "fmp4")  # read from the file by the decoder (MPEG-4 here; the real vv.mp4 reads h264)


def test_REAL_SUBPROCESS_the_default_launcher_creates_thumbnails_in_a_separate_process(client, old_job):
    jid = old_job
    before = snapshot(jid)
    assert client.post(f"/api/investigations/{jid}/thumbnails").status_code == 200
    videojobs.manager.thumb_launcher = videojobs.launch_thumbs_process  # the real thing
    videojobs.manager.tick()
    deadline = time.time() + 150
    while time.time() < deadline:
        videojobs.manager.tick()
        j = client.get(f"/api/investigations/{jid}").json()
        if j["thumbs"]["state"] not in ("queued", "running"):
            break
        time.sleep(1)
    assert j["thumbs"]["state"] == "" and "Created face boxes and thumbnails for 2 of 2" in j["thumbs"]["note"], j["thumbs"]
    assert snapshot(jid) == before and len(thumb_files(jid)) == 2
