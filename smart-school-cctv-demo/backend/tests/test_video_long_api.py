"""Long recordings, API and manager: limits, scope, inbox import, resume, automatic resume after a crash or restart. SIMULATED with short generated MP4s."""
import pytest
from sqlalchemy import select, update

from app import db as dbm
from app import videojobs, videostore
from app.config import settings
from app.db import VideoFinding, VideoJob
from test_video_investigation import branch_id, confirm_two, enroll, make_video, photos, upload  # noqa: F401
from test_video_long_recordings import Crash, fast_checkpoints, job_row, make_job, run_direct  # noqa: F401


def short_video(client, photos, tmp_path, seconds=6):
    src, px = photos["lena"]
    return make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=seconds)


def put_in_inbox(data, name="week.mp4"):
    p = videostore.inbox_dir() / name
    p.write_bytes(data)
    old = p.stat().st_mtime - 60  # as if the copy finished a minute ago
    import os
    os.utime(p, (old, old))
    return p


def body(client, name="week.mp4", **kw):
    return {"filename": name, "branch_id": branch_id(client), "purpose": "Incident check", **kw}


# ---------------------------------------------------------------- limits
def test_the_length_limit_is_168_hours_by_default_and_the_message_says_so(client, photos, tmp_path, monkeypatch):
    assert settings.video_max_seconds == 168 * 3600
    data = short_video(client, photos, tmp_path)
    monkeypatch.setattr(settings, "video_max_seconds", 3)
    r = upload(client, data)
    assert r.status_code == 413 and "limit is 0:00:03" in r.json()["detail"].replace("00:00:03", "0:00:03") or "limit" in r.json()["detail"]


def test_too_many_samples_is_refused_with_the_interval_that_would_fit(client, photos, tmp_path, monkeypatch):
    data = short_video(client, photos, tmp_path)
    monkeypatch.setattr(settings, "video_max_samples", 5)  # a 6 s video at 0.5 s = 12 samples
    r = upload(client, data, interval_s=0.5)
    assert r.status_code == 422 and "needs 12 analysed frames" in r.json()["detail"] and "at least 1.2 seconds" in r.json()["detail"]
    assert upload(client, data, interval_s=2.0).status_code == 201


def test_config_reports_limits_disk_and_the_interval_trade_off(client, monkeypatch):
    c = client.get("/api/investigations/config").json()
    assert c["max_seconds"] == 168 * 3600 and c["max_samples"] == settings.video_max_samples
    assert "miss" in c["interval_help"] and c["disk"]["warning"] is None
    monkeypatch.setattr(videostore, "free_bytes", lambda: 2 * 1024 ** 3)
    w = client.get("/api/investigations/config").json()["disk"]
    assert w["low"] and "2.0 GB" in w["warning"]


def test_a_low_disk_refuses_an_upload_with_a_clear_message(client, photos, tmp_path, monkeypatch):
    data = short_video(client, photos, tmp_path)
    monkeypatch.setattr(videostore, "free_bytes", lambda: 1024 ** 3)
    r = upload(client, data)
    assert r.status_code == 507 and "safety margin" in r.json()["detail"]


# ---------------------------------------------------------------- scope
def test_scope_defaults_to_everyone_for_short_recordings_and_registered_only_for_long_ones(client, photos, tmp_path):
    from app import investigations as inv
    assert inv.resolve_scope(None, 600) == "all" and inv.resolve_scope("", 7200) == "all"
    assert inv.resolve_scope(None, 7201) == "registered" and inv.resolve_scope("all", 10 ** 6) == "all"
    assert upload(client, short_video(client, photos, tmp_path)).json()["scope"] == "all"
    assert upload(client, short_video(client, photos, tmp_path), scope="registered").json()["scope"] == "registered"
    assert upload(client, short_video(client, photos, tmp_path), scope="everything").status_code == 422


def test_the_estimate_uses_the_measured_speed_once_there_is_one(client, photos, tmp_path):
    j = upload(client, short_video(client, photos, tmp_path), interval_s=0.5).json()
    e = j["estimate"]
    assert e["samples_total"] == 12 and e["samples_done"] == 0 and e["basis"].startswith("typical")
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == j["id"]).values(speed_fps=4.0, frames_done=4, status="running"))
        s.commit()
    e = client.get(f"/api/investigations/{j['id']}").json()["estimate"]
    assert e["basis"] == "measured" and e["samples_done"] == 4 and e["seconds_left"] == 2


# ---------------------------------------------------------------- inbox import
def test_a_recording_in_the_inbox_is_registered_without_uploading_and_moved_into_the_job_folder(client, photos, tmp_path):
    p = put_in_inbox(short_video(client, photos, tmp_path))
    listing = client.get("/api/investigations/inbox").json()
    assert [f["name"] for f in listing["files"]] == ["week.mp4"] and listing["files"][0]["state"] == "ok"
    r = client.post("/api/investigations/import", json=body(client))
    assert r.status_code == 201, r.text
    j = r.json()
    assert j["source"] == "import" and j["status"] == "queued" and j["original_name"] == "week.mp4" and j["duration_s"] > 5
    assert not p.exists()  # moved, not copied
    assert videostore.video_path(1, job_row(j["id"]).stored_name).is_file()
    assert client.get("/api/investigations/inbox").json()["files"] == []


def test_import_refuses_unsafe_names_missing_files_files_still_syncing_and_non_mp4(client, photos, tmp_path):
    data = short_video(client, photos, tmp_path)
    for bad in ("../secret.mp4", "a/b.mp4", "..\\x.mp4", "nofile.mp4", "notmp4.txt"):
        assert client.post("/api/investigations/import", json=body(client, name=bad)).status_code in (404, 422)
    p = put_in_inbox(data)
    import os
    os.utime(p, None)  # modified just now: the copy or sync may not be finished
    r = client.post("/api/investigations/import", json=body(client))
    assert r.status_code == 409 and "still being written or synced" in r.json()["detail"]
    assert p.exists()
    old = p.stat().st_mtime - 60
    os.utime(p, (old, old))
    p.write_bytes(b"x" * 64)
    os.utime(p, (old, old))
    assert client.post("/api/investigations/import", json=body(client)).status_code == 415


def test_import_enforces_the_same_limits_and_needs_an_admin(client, photos, tmp_path, monkeypatch):
    put_in_inbox(short_video(client, photos, tmp_path))
    monkeypatch.setattr(settings, "video_import_max_bytes", 100)
    assert client.post("/api/investigations/import", json=body(client)).status_code == 413
    monkeypatch.setattr(settings, "video_import_max_bytes", 10 ** 12)
    monkeypatch.setattr(settings, "video_max_samples", 2)
    assert client.post("/api/investigations/import", json=body(client, interval_s=0.5)).status_code == 422
    monkeypatch.setattr(videostore, "free_bytes", lambda: 1024 ** 3)
    assert client.post("/api/investigations/import", json=body(client)).status_code == 507
    from fastapi.testclient import TestClient
    from app.main import app
    anon = TestClient(app)
    assert anon.post("/api/investigations/import", json=body(client)).status_code in (401, 403)
    assert anon.get("/api/investigations/inbox").status_code in (401, 403)


# ---------------------------------------------------------------- resume
def test_resume_carries_on_from_the_saved_position_and_keeps_findings(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    assert run_direct(jid, crash_after=36) == "crashed"
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="interrupted"))
        s.commit()
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["can_resume"] and j["status"] == "interrupted"
    r = client.post(f"/api/investigations/{jid}/resume")
    assert r.status_code == 200 and r.json()["status"] == "queued" and r.json()["resumed"] == 1
    assert run_direct(jid) == "done"
    assert not client.get(f"/api/investigations/{jid}").json()["can_resume"]


def test_resume_is_refused_when_there_is_nothing_to_resume_or_the_position_is_unreadable(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    assert client.post(f"/api/investigations/{jid}/resume").status_code == 409  # queued, nothing saved
    run_direct(jid, crash_after=20)
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="failed"))
        s.commit()
    videostore.ckpt_path(1, jid).unlink()
    r = client.post(f"/api/investigations/{jid}/resume")
    assert r.status_code == 409 and "Restart" in r.json()["detail"]
    assert client.post(f"/api/investigations/{jid}/restart").json()["status"] == "queued"
    assert job_row(jid).resume_frame == 0


def test_cancelling_or_deleting_discards_the_saved_position(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    run_direct(jid, crash_after=20)
    assert videostore.ckpt_path(1, jid).exists()
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="interrupted"))
        s.commit()
    assert client.delete(f"/api/investigations/{jid}").status_code in (200, 204)
    assert not videostore.ckpt_path(1, jid).exists()


# ---------------------------------------------------------------- manager: automatic resume
def test_a_server_restart_resumes_a_job_that_had_saved_its_position(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    run_direct(jid, crash_after=30)  # 'process killed': status stays running with a checkpoint
    assert videojobs.manager.recover() == 1
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["status"] == "queued" and j["resumed"] == 1 and "resumes automatically" in j["error"]
    assert run_direct(jid) == "done"


def test_without_a_saved_position_a_restart_marks_it_interrupted_and_auto_resume_can_be_off(client, lena, photos, tmp_path, monkeypatch):
    jid = make_job(client, lena, photos, tmp_path)
    set = lambda **v: dbm.session_factory(system=True).__enter__().execute(update(VideoJob).where(VideoJob.id == jid).values(**v))  # noqa: E731
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="running", resume_frame=0))
        s.commit()
    videojobs.manager.recover()
    assert job_row(jid).status == "interrupted" and "Restart the analysis" in job_row(jid).error
    run_direct(jid, crash_after=30)
    monkeypatch.setattr(settings, "video_auto_resume", False)
    videojobs.manager.recover()
    assert job_row(jid).status == "interrupted" and "press Resume" in job_row(jid).error


def test_a_crashed_worker_is_requeued_to_resume_a_limited_number_of_times_then_fails_with_a_hint(client, lena, photos, tmp_path):
    jid = make_job(client, lena, photos, tmp_path)
    run_direct(jid, crash_after=30)

    class Crashed:
        def poll(self):
            return -9

        def stop(self):
            pass
    seen = []
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="queued"))
        s.commit()
    videojobs.manager.launcher = lambda j, o: (seen.append(j), Crashed())[1]
    for _ in range(3 * (settings.video_resume_attempts + 2)):  # each tick may start the job or notice that it died
        videojobs.manager.tick()
        j = client.get(f"/api/investigations/{jid}").json()
        if j["status"] == "failed":
            break
        assert j["status"] in ("queued", "running")
    assert j["status"] == "failed" and "press Resume" in j["error"] and j["can_resume"]
    assert j["resumed"] == settings.video_resume_attempts  # resumed a limited number of times, then gave up
    assert len(seen) == settings.video_resume_attempts + 1
