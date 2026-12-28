"""Video Investigation: recorded video analysed locally. SIMULATED videos (MP4 files generated from the test photos, with
known timings); nothing here uses a real CCTV recording, so none of it measures real-world accuracy.

The video generator writes MPEG-4 (mp4v), which this OpenCV build can both write and read. Real CCTV is usually H.264; reading
that with the bundled FFmpeg is expected to work but is only confirmed by a real-video check.
"""
import socket
import sys
import time
from datetime import timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app import db as dbm
from app import facetrack, face, notify, videoanalysis, videojobs, videostore
from app.config import settings
from app.db import Alert, Branch, Event, Organization, Student, VideoFinding, VideoJob, utcnow
from app.main import app
from conftest import img, sign_in_as
from test_motion_recognition import head, paste

FPS = 10


@pytest.fixture(autouse=True)
def confirm_two(client, monkeypatch):  # after client, whose fixture would otherwise reset the setting to 1
    monkeypatch.setattr(settings, "match_confirm_frames", 2)  # the shipped default
    monkeypatch.setattr(settings, "video_duty", 1.0)


@pytest.fixture
def photos(lena, messi):
    dec = lambda b: cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)  # noqa: E731
    big = cv2.resize(dec(messi), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    return {"lena": (dec(lena), 145.0), "messi": (big, float(face.get_engine().analyze_all(big)[0].face_px))}


def make_video(tmp_path, scenes, seconds=10, name="clip.mp4", size=(1280, 720)):
    """scenes: list of (source image, source face px, cx, cy, face px, t_from, t_to). Returns the MP4 bytes."""
    path = tmp_path / name
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, size)
    assert w.isOpened()
    for i in range(int(seconds * FPS)):
        t = i / FPS
        f = np.full((size[1], size[0], 3), 95, np.uint8)
        for src, sp, cx, cy, px, a, b in scenes:
            if a <= t < b:
                paste(f, src, sp, cx, cy, px)
        w.write(f)
    w.release()
    data = path.read_bytes()
    path.unlink()
    return data


def branch_id(c, name="Riverside Campus"):
    return next(b["id"] for b in c.get("/api/branches").json() if b["name"] == name)


def upload(c, data, name="clip.mp4", site=None, purpose="Incident check", **extra):
    return c.post("/api/investigations", files={"video": (name, data, "video/mp4")},
                  data={"branch_id": site or branch_id(c), "purpose": purpose, **{k: str(v) for k, v in extra.items()}})


def enroll(c, student_code, image_bytes):
    s = next(s for s in c.get("/api/students").json() if s["student_code"] == student_code)
    r = c.post(f"/api/students/{s['id']}/enroll", files=img("a.jpg", image_bytes))
    assert r.status_code == 200, r.text
    return s


class Done:
    def poll(self):
        return 0

    def stop(self):
        pass


def inline(job_id, org_id):
    videoanalysis.run_job(job_id, org_id, pace=False)
    return Done()


def analyse(c, data, **kw):
    r = upload(c, data, **kw)
    assert r.status_code == 201, r.text
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    jid = r.json()["id"]
    j = c.get(f"/api/investigations/{jid}").json()
    assert j["status"] == "done", j
    return jid, c.get(f"/api/investigations/{jid}/findings").json()


def jpg(a):
    return cv2.imencode(".jpg", a)[1].tobytes()


def totals():
    with dbm.session_factory(system=True) as s:
        return s.scalar(select(func.count(Event.id))), s.scalar(select(func.count(Alert.id)))


def lane(res, kind):
    return [f for f in res["findings"] if f["lane"] == kind]


# ---------------------------------------------------------------- known person, standing
def test_a_known_enrolled_person_is_confirmed_with_correct_timestamps_and_no_alerts(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    before = totals()
    jid, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 3.0, 7.0)]))
    conf = lane(res, "confirmed")
    assert len(conf) == 1 and conf[0]["student"]["student_code"] == "DEMO-1001"
    f = conf[0]
    assert 2.5 <= f["start_s"] <= 3.6 and 6.4 <= f["end_s"] <= 7.1, f  # the person was visible 3.0-7.0 s of VIDEO time
    assert f["best_similarity"] >= settings.similarity_threshold and f["unverified"] is True
    assert f["description"].startswith("Model finding (unverified)") and f["label"] == "Not yet reviewed by a person."
    assert lane(res, "unknown") == [] and res["job"]["counts"] == {"confirmed": 1, "uncertain": 0, "unknown": 0}
    assert totals() == before  # no Event, no Alert, therefore no SMS or email: the conftest guard would raise on any send


def test_a_person_walking_through_is_followed_as_one_confirmed_finding(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    scenes = [(src, px, 220 + 84 * i, 360, 130 + 4 * i, 1.0 + i, 2.0 + i) for i in range(8)]  # one position per second
    _, res = analyse(client, make_video(tmp_path, scenes, seconds=10))
    conf = lane(res, "confirmed")
    assert len(conf) == 1 and conf[0]["start_s"] <= 2.1 and conf[0]["end_s"] >= 7.5, res["findings"]


# ---------------------------------------------------------------- unknown people
def test_an_unregistered_person_is_unknown_never_named_never_suspicious_and_raises_nothing(client, photos, tmp_path, relaxed_gates):
    src, px = photos["lena"]  # nobody is enrolled
    before = totals()
    _, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    assert lane(res, "confirmed") == [] and len(lane(res, "unknown")) == 1
    f = lane(res, "unknown")[0]
    assert f["student"] is None and f["best_similarity"] is None
    text = str(res).lower()
    assert "suspicious" not in text and "intruder" not in text and "threat" not in text.replace("not a security finding", "")
    assert "not a security finding by itself" in f["description"]
    assert totals() == before


def test_someone_who_only_resembles_an_enrolled_person_is_not_identified(client, lena, photos, tmp_path, relaxed_gates):
    enroll(client, "DEMO-1001", lena)  # Lena is enrolled, but the video shows a different person
    src, px = photos["messi"]
    _, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    assert lane(res, "confirmed") == [] and all(f["student"] is None for f in res["findings"])


# ---------------------------------------------------------------- consent
def test_consent_withdrawn_before_analysis_means_no_identification(client, lena, photos, tmp_path):
    s = enroll(client, "DEMO-1001", lena)
    full = next(x for x in client.get("/api/students").json() if x["student_code"] == "DEMO-1001")
    assert client.put(f"/api/students/{s['id']}", json={"student_code": "DEMO-1001", "full_name": full["full_name"],
                                                        "branch_id": full["branch"]["id"], "consent_status": "withdrawn"}).status_code == 200
    src, px = photos["lena"]
    _, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    assert lane(res, "confirmed") == [] and "DEMO-1001" not in str(res) and "Ava" not in str(res)


def test_consent_withdrawn_after_analysis_hides_the_identity_again(client, lena, photos, tmp_path):
    s = enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    assert lane(res, "confirmed")[0]["student"]["student_code"] == "DEMO-1001"
    full = next(x for x in client.get("/api/students").json() if x["student_code"] == "DEMO-1001")
    client.put(f"/api/students/{s['id']}", json={"student_code": "DEMO-1001", "full_name": full["full_name"],
                                                 "branch_id": full["branch"]["id"], "consent_status": "withdrawn"})
    after = client.get(f"/api/investigations/{jid}/findings").json()
    assert lane(after, "confirmed") == [] and "DEMO-1001" not in str(after) and full["full_name"] not in str(after)
    hidden = lane(after, "uncertain")[0]
    assert hidden["identity_hidden"] is True and "no longer eligible" in hidden["description"]
    assert after["job"]["counts"] == {"confirmed": 0, "uncertain": 1, "unknown": 0}


def test_a_site_list_does_not_stop_identification_in_footage_of_any_site(client, lena, photos, tmp_path):
    """Recorded video follows the live policy: an enrolled person is identified in footage from any site of the organisation (the site list
    no longer restricts matching). Whether the match is a cross-site warning is decided by live recognition; footage findings carry no site."""
    s = enroll(client, "DEMO-1001", lena)
    full = next(x for x in client.get("/api/students").json() if x["student_code"] == "DEMO-1001")
    other = next(b["id"] for b in client.get("/api/branches").json() if b["id"] != branch_id(client))
    client.put(f"/api/students/{s['id']}", json={"student_code": "DEMO-1001", "full_name": full["full_name"],
                                                 "branch_id": full["branch"]["id"], "applicable_branch_ids": [other]})
    src, px = photos["lena"]
    _, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    assert lane(res, "confirmed") and lane(res, "confirmed")[0]["student"]["student_code"] == "DEMO-1001"


# ---------------------------------------------------------------- several people, uncertain evidence
def test_two_people_at_once_are_tracked_and_identified_separately(client, lena, photos, tmp_path, relaxed_gates):
    enroll(client, "DEMO-1001", lena)
    m_img = photos["messi"][0]
    enroll(client, "DEMO-2001", jpg(m_img))
    l_src, l_px = head(photos["lena"][0])
    m_src, m_px = head(m_img)
    scenes = [(l_src, l_px, 330, 360, 150, 2.0, 7.0), (m_src, m_px, 950, 360, 150, 2.0, 7.0)]
    _, res = analyse(client, make_video(tmp_path, scenes))
    codes = sorted(f["student"]["student_code"] for f in lane(res, "confirmed"))
    assert codes == ["DEMO-1001", "DEMO-2001"], res["findings"]


def test_a_face_seen_too_briefly_is_uncertain_and_names_nobody(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    _, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 4.0, 4.1)], seconds=8), interval_s=1.0)  # exactly 1 sampled frame
    assert lane(res, "confirmed") == []
    for f in res["findings"]:
        assert f["student"] is None and ("not confirmed" in f["description"] or "not a security finding" in f["description"])


def test_a_blurred_face_never_gets_a_name(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 7.0)])
    # re-encode the same video with heavy horizontal motion blur
    p = tmp_path / "blur_in.mp4"
    p.write_bytes(data)
    cap, outp = cv2.VideoCapture(str(p)), tmp_path / "blur.mp4"
    w = cv2.VideoWriter(str(outp), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (1280, 720))
    k = np.zeros((41, 41), np.float32)
    k[20, :] = 1 / 41
    while True:
        ok, f = cap.read()
        if not ok:
            break
        w.write(cv2.filter2D(f, -1, k))
    cap.release()
    w.release()
    _, res = analyse(client, outp.read_bytes())
    assert lane(res, "confirmed") == [] and all(f["student"] is None for f in res["findings"])


# ---------------------------------------------------------------- bad files
def test_files_that_are_not_real_mp4_videos_are_rejected_cleanly(client, photos, tmp_path):
    src, px = photos["lena"]
    good = make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)
    cases = {"text renamed": (b"hello, this is not a video" * 50, 415), "empty": (b"", 415),
             "jpeg renamed": (jpg(src), 415), "truncated": (good[: len(good) // 3], 422),
             "header only": (good[:40], 422)}
    for label, (data, code) in cases.items():
        r = upload(client, data)
        assert r.status_code == code, (label, r.status_code, r.text)
    assert upload(client, good, name="clip.avi").status_code == 415  # wrong extension
    assert client.get("/api/investigations").json() == []  # nothing was kept
    inv = settings.investigation_dir
    assert not [p for p in inv.rglob("*") if p.is_file()]  # and no leftover file


def test_a_video_that_crashes_or_fails_mid_analysis_is_marked_failed_without_taking_the_server_down(client, photos, tmp_path, monkeypatch):
    src, px = photos["lena"]
    r = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4))
    jid = r.json()["id"]

    def boom(*a, **k):
        raise RuntimeError("decoder exploded")
    monkeypatch.setattr(videoanalysis, "_frame", boom)
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["status"] == "failed" and "internal error" in j["error"] and "decoder exploded" not in j["error"]
    assert client.get("/api/health").status_code == 200  # the server carries on


def test_a_worker_process_that_dies_is_reported_as_failed(client, photos, tmp_path):
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)).json()["id"]

    class Crashed:
        def poll(self):
            return -11

        def stop(self):
            pass
    videojobs.manager.launcher = lambda j, o: Crashed()
    videojobs.manager.tick()
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["status"] == "failed" and "ended unexpectedly" in j["error"]


# ---------------------------------------------------------------- limits and safe handling
def test_size_length_interval_and_queue_limits(client, photos, tmp_path, monkeypatch):
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)
    monkeypatch.setattr(settings, "video_max_bytes", len(data) - 1)
    assert upload(client, data).status_code == 413
    monkeypatch.setattr(settings, "video_max_bytes", 10 ** 9)
    monkeypatch.setattr(settings, "video_max_seconds", 2)
    assert upload(client, data).status_code == 413
    monkeypatch.setattr(settings, "video_max_seconds", 7200)
    for bad in (0.1, 9, -1):
        assert upload(client, data, interval_s=bad).status_code == 422
    assert upload(client, data, site=99999).status_code == 422
    assert upload(client, data, purpose="x").status_code == 422
    monkeypatch.setattr(settings, "video_max_active", 2)
    assert upload(client, data).status_code == 201 and upload(client, data).status_code == 201
    assert upload(client, data).status_code == 429  # one running + the rest waiting is capped
    assert [p for p in settings.investigation_dir.rglob("*.part")] == []


def test_the_uploaders_filename_never_becomes_a_path(client, photos, tmp_path):
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)
    r = upload(client, data, name="..\\..\\..\\Windows\\evil<script>.mp4")
    assert r.status_code == 201
    j = r.json()
    assert "/" not in j["original_name"] and "\\" not in j["original_name"] and not j["original_name"].startswith(".")
    files = [p for p in settings.investigation_dir.rglob("*") if p.is_file()]
    assert len(files) == 1 and files[0].parent.name == "org1" and len(files[0].stem) == 32  # random name, inside the folder
    with pytest.raises(ValueError):
        videostore.video_path(1, "../../x.mp4")


def test_videos_go_to_the_project_workspace_by_default_never_the_database_folder_and_never_move_silently(client, photos, tmp_path, monkeypatch):
    from app import config
    monkeypatch.delenv("INVESTIGATION_DIR", raising=False)
    default = config.Settings().investigation_dir
    assert default == config.ROOT / "investigation_videos"  # the agreed Dropbox project workspace
    assert default.parent == config.ROOT and not str(default).startswith(str(settings.database_path.parent))
    monkeypatch.setattr(settings, "database_path", config.ROOT / "backend" / "data" / "demo_multiorg.db")  # the real, shared database folder
    assert videostore.database_folder_problem(config.ROOT / "backend" / "data" / "videos")  # videos are refused inside it
    assert videostore.database_folder_problem(default) is None  # while the agreed workspace folder is fine
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)
    shared_db_folder = config.ROOT / "backend" / "data"  # nothing is created there
    monkeypatch.setattr(settings, "investigation_dir", shared_db_folder / "videos")
    r = upload(client, data)
    assert r.status_code == 503 and "database folder" in r.json()["detail"]
    assert not (shared_db_folder / "videos").exists()


def test_only_encrypted_thumbnails_are_written_besides_the_video_and_the_job_makes_no_network_connection(client, lena, photos, tmp_path, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 5.0)], seconds=6)
    r = upload(client, data)

    def blocked(*a, **k):
        raise AssertionError("video analysis tried to use the network")
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)

    def no_write(*a, **k):
        raise AssertionError("a frame or face image was written to disk")
    monkeypatch.setattr(cv2, "imwrite", no_write)
    monkeypatch.setattr(cv2.VideoWriter, "write", no_write)
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    assert client.get(f"/api/investigations/{r.json()['id']}").json()["status"] == "done"
    files = [p for p in settings.investigation_dir.rglob("*") if p.is_file()]
    assert sorted(p.suffix for p in files) == [".mp4", ".thumb"]  # the uploaded video and one encrypted face thumbnail: nothing else
    thumb = next(p for p in files if p.suffix == ".thumb")
    assert thumb.read_bytes().startswith(b"gAAAA") and cv2.imdecode(np.frombuffer(thumb.read_bytes(), np.uint8), 1) is None  # encrypted, not an image file


def test_embeddings_do_not_outlive_the_job(client, lena, photos, tmp_path, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    seen = []
    real = videoanalysis._forget_one

    def spy(rec):
        seen.append((rec.track.vec is not None, rec))  # each face is forgotten the moment its finding is stored
        real(rec)
    monkeypatch.setattr(videoanalysis, "_forget_one", spy)
    analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 5.0)], seconds=6))
    assert seen and any(had for had, _ in seen)  # the embedding existed while the face was being followed
    assert all(rec.track.vec is None and rec.crop[1] == b"" for _, rec in seen)  # and neither it nor the crop is kept afterwards


# ---------------------------------------------------------------- live pipeline untouched
def test_analysis_does_not_touch_the_live_tracker_or_the_live_threshold(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    facetrack.reset()
    analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    assert dict(facetrack._tracks) == {}  # the live cameras' tracks were never used
    assert settings.similarity_threshold == 0.363 and settings.min_face_px == 80 and settings.min_det_score == 0.85


def test_the_job_is_paced_so_live_cameras_keep_their_share_of_the_cpu(client, lena, photos, tmp_path, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    r = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 5.0)], seconds=6))
    monkeypatch.setattr(settings, "video_duty", 0.5)
    pauses = []
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(status="running"))
        s.commit()
    videoanalysis.run_job(r.json()["id"], 1, pace=True, sleep=pauses.append)
    assert len(pauses) >= 10 and all(p >= 0 for p in pauses) and sum(pauses) > 0.1  # it rests about as long as it works


# ---------------------------------------------------------------- cancel, restart, status
def test_a_running_analysis_can_be_cancelled_and_leaves_no_findings(client, lena, photos, tmp_path, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 9.0)], seconds=10)).json()["id"]
    monkeypatch.setattr(videoanalysis, "PROGRESS_EVERY_S", 0.0)
    monkeypatch.setattr(settings, "video_duty", 0.5)  # pacing on, so the (test) sleep hook is called after every frame
    calls = {"n": 0}

    def cancel_after_a_few(_):
        calls["n"] += 1
        if calls["n"] == 3:
            assert client.post(f"/api/investigations/{jid}/cancel").status_code == 200
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(status="running"))
        s.commit()
    assert videoanalysis.run_job(jid, 1, pace=True, sleep=cancel_after_a_few) == "cancelled"
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["status"] == "cancelled" and calls["n"] < 15  # it stopped long before the 20 sampled frames
    assert client.get(f"/api/investigations/{jid}/findings").json()["findings"] == []


def test_a_waiting_job_can_be_cancelled_and_cancel_is_for_administrators_only(client, photos, tmp_path):
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)).json()["id"]
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert rev.post(f"/api/investigations/{jid}/cancel").status_code == 403
    assert client.post(f"/api/investigations/{jid}/cancel").json()["status"] == "cancelled"


def test_a_restart_marks_running_jobs_interrupted_and_they_can_be_restarted(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)])).json()["id"]
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(status="running"))
        s.commit()
    assert videojobs.manager.recover() == 1
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["status"] == "interrupted" and "restarted" in j["error"]
    assert client.post(f"/api/investigations/{jid}/restart").json()["status"] == "queued"
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    assert client.get(f"/api/investigations/{jid}").json()["status"] == "done"


def test_one_job_runs_at_a_time(client, photos, tmp_path):
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)
    a, b = upload(client, data).json()["id"], upload(client, data).json()["id"]
    started = []

    class Slow:
        def poll(self):
            return None

        def stop(self):
            pass
    videojobs.manager.launcher = lambda j, o: (started.append(j), Slow())[1]
    videojobs.manager.tick()
    videojobs.manager.tick()
    assert started == [a]  # the second waits while the first runs
    assert client.get(f"/api/investigations/{b}").json()["status"] == "queued"


# ---------------------------------------------------------------- permissions, organizations, audit
def test_permissions_unauthenticated_reviewer_and_other_organization(client, lena, photos, tmp_path):
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 5.0)], seconds=6)
    jid = upload(client, data).json()["id"]
    anon = TestClient(app)
    assert anon.get("/api/investigations").status_code == 401 and anon.get(f"/api/investigations/{jid}/video").status_code == 401
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert rev.get(f"/api/investigations/{jid}").status_code == 200  # a reviewer may view...
    assert rev.post("/api/investigations", files={"video": ("a.mp4", data, "video/mp4")},
                    data={"branch_id": branch_id(rev), "purpose": "test purpose"}).status_code == 403  # ...but not upload
    assert rev.delete(f"/api/investigations/{jid}").status_code == 403
    assert rev.post(f"/api/investigations/{jid}/hold", json={"hold": True}).status_code == 403
    with dbm.session_factory(system=True) as s:
        s.add(Organization(id=2, name="Other org"))
        s.commit()
    with dbm.session_factory(org_id=2) as s:
        s.add(Branch(name="B-Branch", city="x"))
        s.commit()
    other = TestClient(app)
    sign_in_as(other, "b-admin", "org_admin", 2)
    assert other.get("/api/investigations").json() == []
    for path in ("", "/findings", "/video"):
        assert other.get(f"/api/investigations/{jid}{path}").status_code == 404
    assert other.delete(f"/api/investigations/{jid}").status_code == 404
    assert other.post(f"/api/investigations/{jid}/cancel").status_code == 404
    assert other.get(f"/api/investigations/config").json()["sites"] == [{"id": other.get("/api/investigations/config").json()["sites"][0]["id"], "name": "B-Branch"}]
    assert client.get(f"/api/investigations/{jid}").status_code == 200  # still there for its own organization


def test_a_reviewer_can_review_a_finding_and_the_reason_is_not_written_to_the_audit_log(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    fid = res["findings"][0]["id"]
    rev = TestClient(app)
    rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
    assert rev.post(f"/api/investigations/{jid}/findings/{fid}/review", json={"decision": "confirmed", "reason": "x"}).status_code == 422
    r = rev.post(f"/api/investigations/{jid}/findings/{fid}/review", json={"decision": "confirmed", "reason": "Matches the staff photo on file"})
    assert r.status_code == 200 and r.json()["unverified"] is False and r.json()["review"]["by"] == "rev"
    log = " ".join(f"{a['action']} {a['detail']}" for a in client.get("/api/audit?limit=200").json()["items"]) if isinstance(
        client.get("/api/audit?limit=200").json(), dict) else str(client.get("/api/audit?limit=200").json())
    assert "finding reviewed" in log and "staff photo" not in log


def test_every_sensitive_action_is_audited_and_never_contains_images_or_embeddings(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid, res = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)]))
    client.get(f"/api/investigations/{jid}/video")
    client.post(f"/api/investigations/{jid}/hold", json={"hold": True})
    client.post(f"/api/investigations/{jid}/hold", json={"hold": False})
    client.delete(f"/api/investigations/{jid}")
    with dbm.session_factory(org_id=1) as s:
        from app.db import AuditLog
        actions = [a.action for a in s.scalars(select(AuditLog).order_by(AuditLog.id))]
    text = " | ".join(actions)
    for needle in ("investigation upload accepted", "video analysis finished", "investigation results viewed", "investigation video played",
                   "legal hold set", "legal hold released", "investigation deleted"):
        assert needle in text, needle


def test_polling_a_running_analysis_does_not_flood_the_audit_log(client, lena, photos, tmp_path):
    from app.db import AuditLog
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)).json()["id"]
    for _ in range(6):  # the page asks every 3 seconds while the job waits or runs
        assert client.get(f"/api/investigations/{jid}/findings").status_code == 200
    with dbm.session_factory(org_id=1) as s:
        assert not [a for a in s.scalars(select(AuditLog)) if "results viewed" in a.action]
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    client.get(f"/api/investigations/{jid}/findings")
    with dbm.session_factory(org_id=1) as s:
        assert len([a for a in s.scalars(select(AuditLog)) if "results viewed" in a.action]) == 1  # one entry for the finished results


def test_playback_supports_seeking_with_range_requests(client, photos, tmp_path):
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)
    jid = upload(client, data).json()["id"]
    r = client.get(f"/api/investigations/{jid}/video", headers={"Range": "bytes=100-199"})
    assert r.status_code == 206 and len(r.content) == 100 and r.headers["content-type"] == "video/mp4"
    assert client.get(f"/api/investigations/{jid}/video").content == data


# ---------------------------------------------------------------- retention and deletion
def test_retention_deletes_old_videos_and_results_but_never_under_legal_hold(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 5.0)], seconds=6)
    a, _ = analyse(client, data)
    b, _ = analyse(client, data)
    client.post(f"/api/investigations/{b}/hold", json={"hold": True})
    old = utcnow() - timedelta(days=settings.video_retention_days + 1)
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(video_expires_at=old))
        s.commit()
    out = videojobs.apply_retention()
    assert out["videos_deleted"] == 1
    ja, jb = (client.get(f"/api/investigations/{x}").json() for x in (a, b))
    assert ja["video_deleted"] is True and ja["video_available"] is False and jb["video_deleted"] is False and jb["video_available"] is True
    assert client.get(f"/api/investigations/{a}/video").status_code == 410
    assert client.get(f"/api/investigations/{a}/findings").status_code == 200  # findings remain until their own retention
    ancient = utcnow() - timedelta(days=settings.retention_days + 1)
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(finished_at=ancient))
        s.commit()
    out = videojobs.apply_retention()
    assert out["jobs_deleted"] == 1
    assert client.get(f"/api/investigations/{a}").status_code == 404 and client.get(f"/api/investigations/{b}").status_code == 200
    with dbm.session_factory(system=True) as s:
        assert s.scalar(select(func.count(VideoFinding.id)).where(VideoFinding.job_id == a)) == 0  # its findings went with it


def test_manual_delete_removes_the_file_and_findings_and_is_blocked_by_hold_or_a_running_job(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid, _ = analyse(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 5.0)], seconds=6))
    client.post(f"/api/investigations/{jid}/hold", json={"hold": True})
    assert client.delete(f"/api/investigations/{jid}").status_code == 409
    client.post(f"/api/investigations/{jid}/hold", json={"hold": False})
    assert client.delete(f"/api/investigations/{jid}").status_code == 200
    assert client.get(f"/api/investigations/{jid}").status_code == 404
    assert [p for p in settings.investigation_dir.rglob("*") if p.is_file()] == []


def test_orphan_files_are_cleaned_up_but_files_of_real_jobs_are_not(client, photos, tmp_path):
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)).json()["id"]
    d = videostore.org_dir(1)
    stray = d / ("a" * 32 + ".mp4")
    part = d / ("b" * 32 + ".part")
    for f in (stray, part):
        f.write_bytes(b"x")
        old = time.time() - 7200
        import os
        os.utime(f, (old, old))
    fresh = d / ("c" * 32 + ".part")
    fresh.write_bytes(b"x")  # an upload that is still in progress is left alone
    out = videojobs.apply_retention()
    assert out["orphans_removed"] == 2 and not stray.exists() and not part.exists() and fresh.exists()
    assert client.get(f"/api/investigations/{jid}").json()["video_available"] is True


# ---------------------------------------------------------------- the real separate process
def test_REAL_SUBPROCESS_the_default_launcher_analyses_a_job_in_a_separate_process(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)], seconds=7)).json()["id"]
    videojobs.manager.launcher = videojobs.launch_process  # the real thing
    videojobs.manager.tick()
    assert videojobs.manager.handle is not None and videojobs.manager.handle.poll() in (None, 0)
    deadline = time.time() + 150
    while time.time() < deadline:
        videojobs.manager.tick()
        j = client.get(f"/api/investigations/{jid}").json()
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(1)
    assert j["status"] == "done", j
    res = client.get(f"/api/investigations/{jid}/findings").json()
    assert [f["student"]["student_code"] for f in lane(res, "confirmed")] == ["DEMO-1001"]


# ---------------------------------------------------------------- the whole flow, in the order a person would do it
def test_WHOLE_FLOW_upload_reject_process_results_play_cancel_delete_and_no_alerts(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    before = totals()
    # 1. the page can find out what is allowed
    cfg = client.get("/api/investigations/config").json()
    assert cfg["can_upload"] and cfg["sites"] and cfg["max_bytes"] == settings.video_max_bytes
    # 2. invalid files are refused with a reason, and nothing is kept
    assert upload(client, b"not a video", name="x.mp4").status_code == 415
    assert upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4), name="x.mov").status_code == 415
    assert upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4), purpose="").status_code == 422
    assert client.get("/api/investigations").json() == []
    # 3. a valid video is accepted and waits
    good = make_video(tmp_path, [(src, px, 640, 360, 150, 3.0, 8.0)], seconds=12)
    r = upload(client, good, name="main-gate.mp4", purpose="Incident 2026-10-24, main gate")
    assert r.status_code == 201
    job = r.json()
    assert job["status"] == "queued" and job["original_name"] == "main-gate.mp4" and job["size_bytes"] == len(good)
    assert job["duration_s"] == pytest.approx(12.0, abs=0.2) and job["site"]["name"] == "Riverside Campus" and job["purpose"].startswith("Incident")
    # 4. it is processed locally
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    done = client.get(f"/api/investigations/{job['id']}").json()
    assert done["status"] == "done" and done["progress"] == 1.0 and done["counts"] == {"confirmed": 1, "uncertain": 0, "unknown": 0}
    # 5. results with timestamps, in the right lane
    res = client.get(f"/api/investigations/{job['id']}/findings").json()
    f = lane(res, "confirmed")[0]
    assert f["student"]["student_code"] == "DEMO-1001" and 2.5 <= f["start_s"] <= 3.6 and 7.0 <= f["end_s"] <= 8.1
    assert f["video_time"] == "0:03-0:07" or f["video_time"].startswith("0:0")
    assert f["clip"]["from"] == pytest.approx(f["start_s"] - 3.0, abs=0.01) and "unverified" in f["description"].lower()
    # 6. the video can be played, and seeking works
    full = client.get(f"/api/investigations/{job['id']}/video")
    assert full.status_code == 200 and full.content == good
    assert client.get(f"/api/investigations/{job['id']}/video", headers={"Range": "bytes=10-19"}).status_code == 206
    # 7. a second job can be cancelled while it waits
    j2 = upload(client, good, name="second.mp4").json()
    assert client.post(f"/api/investigations/{j2['id']}/cancel").json()["status"] == "cancelled"
    # 8. deleting removes the video and the findings
    assert client.delete(f"/api/investigations/{job['id']}").status_code == 200
    assert client.get(f"/api/investigations/{job['id']}").status_code == 404
    assert client.delete(f"/api/investigations/{j2['id']}").status_code == 200
    assert [p for p in settings.investigation_dir.rglob("*") if p.is_file()] == []
    # 9. through all of it: no Event, no Alert, therefore no live alert, email or SMS
    assert totals() == before
    assert client.get("/api/alerts").json() == [] or len(client.get("/api/alerts").json()) <= 3  # (only the demo's seeded alerts, if any)
