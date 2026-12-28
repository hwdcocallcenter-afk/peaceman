"""Video Investigation results page: where each face was (for the overlay on the player), real face thumbnails, and their
protection. SIMULATED videos (generated MP4s from the test photos); nothing here measures real-world accuracy.
"""
import contextlib
import sqlite3

import cv2
import numpy as np
import pytest
from sqlalchemy import func, select

from app import db as dbm
from app import videoanalysis, videojobs, videostore
from app.config import settings
from app.db import Alert, Event, VideoFinding
from test_motion_recognition import head
from test_video_investigation import (analyse, confirm_two, enroll, inline, lane, make_video, photos, totals, upload)  # noqa: F401
from test_video_storage_and_sync import db as sqlite  # noqa: F401


def thumb(client, jid, f):
    return client.get(f["thumb_url"]) if f["thumb_url"] else None


def decode(data):
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def sharpness(img):
    return float(cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


@pytest.fixture
def known_and_unknown(client, lena, photos, tmp_path, relaxed_gates):
    """Lena (enrolled) and Messi (not enrolled) in one video, at different times."""
    enroll(client, "DEMO-1001", lena)
    l_src, l_px = photos["lena"]
    m_src, m_px = photos["messi"]
    scenes = [(l_src, l_px, 640, 360, 150, 1.0, 5.0), (m_src, m_px, 640, 360, 150, 6.0, 10.0)]
    return analyse(client, make_video(tmp_path, scenes, seconds=12))


# ---------------------------------------------------------------- boxes for the overlay
def test_every_finding_carries_real_face_positions_as_fractions_of_the_frame(client, known_and_unknown):
    jid, res = known_and_unknown
    assert len(res["findings"]) >= 2
    for f in res["findings"]:
        assert f["boxes"], f
        for t, x, y, w, h in f["boxes"]:
            assert 0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1 and x + w <= 1.001 and y + h <= 1.001
            assert f["start_s"] - 1.5 <= t <= f["end_s"] + 1.5  # only this finding's time span, plus a little either side
    conf = lane(res, "confirmed")[0]
    # the face was pasted at the centre of a 1280x720 frame, about 150 px wide: the box must be there, not made up
    mid = conf["boxes"][len(conf["boxes"]) // 2]
    assert abs((mid[1] + mid[3] / 2) - 0.5) < 0.06 and abs((mid[2] + mid[4] / 2) - 0.5) < 0.12 and 0.07 < mid[3] < 0.25


def test_boxes_are_sampled_at_the_analysis_interval_in_video_time(client, known_and_unknown):
    _, res = known_and_unknown
    times = [b[0] for b in lane(res, "confirmed")[0]["boxes"]]
    gaps = np.diff(times)
    assert len(times) >= 6 and np.all(gaps > 0.3) and np.all(gaps < 0.7)  # every 0.5 s


# ---------------------------------------------------------------- thumbnails
def test_thumbnails_are_real_crops_of_the_faces_in_the_uploaded_video(client, known_and_unknown):
    jid, res = known_and_unknown
    c, u = lane(res, "confirmed")[0], lane(res, "unknown")[0]
    for f in (c, u):
        r = thumb(client, jid, f)
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and "no-store" in r.headers["cache-control"]
        img = decode(r.content)
        assert img is not None and 24 <= max(img.shape[:2]) <= videoanalysis.CROP_MAX and len(r.content) < 40_000
    cimg, uimg = decode(thumb(client, jid, c).content), decode(thumb(client, jid, u).content)
    assert sharpness(cimg) > 3 * sharpness(uimg)  # the registered person's crop is clear; the unknown face is a coarse mosaic


def test_the_mosaic_for_unknown_and_uncertain_faces_is_really_blocky_and_confirmed_ones_are_left_clear():
    rng = np.random.default_rng(3)
    noise = rng.integers(0, 255, (150, 140, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", noise)
    jpeg = buf.tobytes()
    assert videoanalysis.thumb_for("confirmed", jpeg) == jpeg  # a registered, consenting person's crop is kept as it is
    for kind in ("unknown", "uncertain"):
        m = decode(videoanalysis.thumb_for(kind, jpeg))
        assert m.shape == noise.shape and sharpness(m) < sharpness(noise) / 20
        b = videoanalysis.PIXELATE_BLOCK
        inside = np.abs(m[:, 1:b - 1].astype(int) - m[:, 0:b - 2].astype(int)).mean()  # neighbouring pixels inside one block
        assert inside < 6  # a block is (almost) one colour: the face cannot be recognised from it


def test_each_thumbnail_is_the_face_of_ITS_finding_not_a_placeholder(client, known_and_unknown, lena, photos):
    jid, res = known_and_unknown
    from app import face
    ref = face.get_engine().analyze(photos["lena"][0]).feature
    crop = decode(thumb(client, jid, lane(res, "confirmed")[0]).content)
    big = cv2.resize(crop, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    a = face.get_engine().analyze_all(big)[0]
    assert a.ok and face.cosine(a.feature, ref) > settings.similarity_threshold  # the stored crop really is the enrolled face


def test_thumbnail_files_are_encrypted_in_the_investigation_folder_and_nothing_readable_is_left(client, known_and_unknown):
    jid, res = known_and_unknown
    files = sorted((settings.investigation_dir / "org1" / "thumbs" / str(jid)).glob("*"))
    assert len(files) == len(res["findings"]) and all(p.suffix == ".thumb" for p in files)
    for p in files:
        raw = p.read_bytes()
        assert raw.startswith(b"gAAAA") and decode(raw) is None  # a Fernet token, not an image
    assert not list(settings.investigation_dir.rglob("*.jpg")) and not list(settings.investigation_dir.rglob("*.png"))


def test_thumbnails_need_a_sign_in_and_stay_inside_the_organization(client, known_and_unknown):
    from fastapi.testclient import TestClient
    from app.db import Branch, Organization
    from app.main import app
    from conftest import sign_in_as
    jid, res = known_and_unknown
    url = lane(res, "confirmed")[0]["thumb_url"]
    assert TestClient(app).get(url).status_code == 401
    rev = TestClient(app)
    rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
    assert rev.get(url).status_code == 200  # a reviewer may look
    with dbm.session_factory(system=True) as s:
        s.add(Organization(id=2, name="Other org"))
        s.commit()
    other = TestClient(app)
    sign_in_as(other, "b-admin", "org_admin", 2)
    assert other.get(url).status_code == 404
    assert client.get(f"/api/investigations/{jid}/findings/999999/thumb").status_code == 404


def test_withdrawn_consent_removes_the_registered_persons_face_from_the_results(client, known_and_unknown):
    jid, res = known_and_unknown
    c = lane(res, "confirmed")[0]
    s = next(x for x in client.get("/api/students").json() if x["student_code"] == "DEMO-1001")
    client.put(f"/api/students/{s['id']}", json={"student_code": "DEMO-1001", "full_name": s["full_name"], "branch_id": s["branch"]["id"],
                                                 "consent_status": "withdrawn"})
    assert client.get(c["thumb_url"]).status_code == 404  # the file still exists, but is never served again
    after = client.get(f"/api/investigations/{jid}/findings").json()
    hidden = next(f for f in after["findings"] if f["id"] == c["id"])
    assert hidden["thumb_url"] is None and hidden["student"] is None and hidden["lane"] == "uncertain"
    assert "DEMO-1001" not in str(after) and s["full_name"] not in str(after)


def test_unknown_faces_are_never_described_as_suspicious_on_the_results_page(client, known_and_unknown):
    _, res = known_and_unknown
    text = str(res).lower()
    assert "suspicious" not in text and "intruder" not in text and "threat" not in text.replace("not a security finding", "")


# ---------------------------------------------------------------- cleanup
def thumb_files():
    return [p for p in settings.investigation_dir.rglob("*.thumb")]


def test_thumbnails_are_removed_when_a_job_is_deleted_run_again_or_expires(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    data = make_video(tmp_path, [(src, px, 640, 360, 150, 2.0, 6.0)], seconds=8)
    a, _ = analyse(client, data)
    b, _ = analyse(client, data)
    assert len(thumb_files()) == 2
    # run again: the old thumbnails go, new ones replace them
    old = {p.name for p in thumb_files() if f"{a}" == p.parent.name}
    assert client.post(f"/api/investigations/{a}/restart").status_code == 200
    assert not [p for p in thumb_files() if p.parent.name == str(a)]
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    assert len([p for p in thumb_files() if p.parent.name == str(a)]) == 1 and old
    # delete
    assert client.delete(f"/api/investigations/{a}").status_code == 200
    assert not [p for p in thumb_files() if p.parent.name == str(a)] and len(thumb_files()) == 1
    # expiry of the results
    from datetime import timedelta
    from sqlalchemy import update
    from app.db import VideoJob, utcnow
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(finished_at=utcnow() - timedelta(days=settings.retention_days + 1)))
        s.commit()
    assert videojobs.apply_retention()["jobs_deleted"] == 1 and thumb_files() == []


def test_a_cancelled_analysis_leaves_no_thumbnails(client, lena, photos, tmp_path, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    src, px = photos["lena"]
    jid = upload(client, make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 9.0)], seconds=10)).json()["id"]
    monkeypatch.setattr(videoanalysis, "PROGRESS_EVERY_S", 0.0)
    monkeypatch.setattr(settings, "video_duty", 0.5)
    n = {"k": 0}

    def stop_soon(_):
        n["k"] += 1
        if n["k"] == 3:
            client.post(f"/api/investigations/{jid}/cancel")
    from sqlalchemy import update
    from app.db import VideoJob
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).values(status="running"))
        s.commit()
    assert videoanalysis.run_job(jid, 1, pace=True, sleep=stop_soon) == "cancelled"
    assert thumb_files() == []


def test_in_a_synced_folder_thumbnails_of_a_job_the_database_does_not_know_are_not_deleted(client, lena, photos, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "investigation_dir", tmp_path / "Dropbox" / "investigation_videos")
    stray = videostore.thumb_dir(1, 777)
    stray.mkdir(parents=True)
    (stray / "1.thumb").write_bytes(b"x")  # a job whose database record has not synced to this computer yet
    assert videojobs.apply_retention()["orphans_removed"] == 0 and (stray / "1.thumb").exists()
    monkeypatch.setattr(settings, "investigation_dir", tmp_path / "local")
    stray2 = videostore.thumb_dir(1, 778)
    stray2.mkdir(parents=True)
    (stray2 / "1.thumb").write_bytes(b"x")
    assert videojobs.apply_retention()["orphans_removed"] == 1 and not stray2.exists()  # on a local folder, leftovers are cleaned


# ---------------------------------------------------------------- no live side effects, existing databases
def test_none_of_this_creates_events_alerts_or_notifications(client, known_and_unknown):
    with dbm.session_factory(system=True) as s:
        assert s.scalar(select(func.count(Event.id)).where(Event.input_source != "sample")) == 0
        from app.db import NotificationLog
        assert s.scalar(select(func.count(NotificationLog.id))) == 0


def test_an_existing_database_gets_the_new_columns_and_keeps_its_findings(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    monkeypatch.setattr(settings, "database_path", path)
    monkeypatch.setattr(settings, "database_url", "")
    dbm.init_engine(path)
    org = dbm.ensure_default_org()
    with dbm.session_factory(org_id=org) as s:
        dbm.seed(s)
        br = s.scalars(select(dbm.Branch)).first()
        job = dbm.VideoJob(created_by="x", original_name="a.mp4", stored_name="a" * 32 + ".mp4", size_bytes=1, branch_id=br.id, purpose="old job",
                           status="done")
        s.add(job)
        s.flush()
        s.add(VideoFinding(job_id=job.id, kind="unknown", start_s=1.0, end_s=2.0, frames=3))
        s.commit()
    dbm._engine.dispose()
    with contextlib.closing(sqlite3.connect(path)) as c:  # a database made before this feature
        c.execute("alter table video_findings drop column boxes")
        c.execute("alter table video_findings drop column has_thumb")
        c.commit()
    dbm.init_engine(path)  # what the server does at start
    with dbm.session_factory(org_id=org) as s:
        f = s.scalars(select(VideoFinding)).one()
        assert f.kind == "unknown" and f.boxes == "" and f.has_thumb is False  # the old finding is intact, with safe defaults
    from app.investigations import finding_dict
    with dbm.session_factory(org_id=org) as s:
        f = s.scalars(select(VideoFinding)).one()
        from app.db import utcnow
        d = finding_dict(f, f.job if hasattr(f, "job") else s.get(dbm.VideoJob, f.job_id), utcnow())
        assert d["boxes"] == [] and d["thumb_url"] is None  # the page copes with results from before this feature
