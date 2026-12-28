"""Video Investigation on a Dropbox-synced workspace: where videos live, the one-server-at-a-time lock, and safe handling of an
incomplete sync. SIMULATED (generated MP4s, fake "other computers"); a real two-computer Dropbox check is a manual step.
"""
import contextlib
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import update

from app import db as dbm
from app import serverlock, videojobs, videostore
from app.config import BACKEND, settings
from app.db import VideoJob
from app.main import app
from conftest import img
from test_video_investigation import (analyse, branch_id, enroll, inline, lane, make_video, photos, upload)  # noqa: F401


@pytest.fixture
def synced_dir(tmp_path, monkeypatch):
    d = tmp_path / "Dropbox" / "my system" / "investigation_videos"  # a folder inside a "Dropbox" folder
    monkeypatch.setattr(settings, "investigation_dir", d)
    return d


def small_video(tmp_path, photos):
    src, px = photos["lena"]
    return make_video(tmp_path, [(src, px, 640, 360, 150, 1.0, 3.0)], seconds=4)


# ---------------------------------------------------------------- where videos are kept
def test_a_synced_folder_is_allowed_for_development_and_is_always_stated_not_silent(client, photos, tmp_path, synced_dir):
    cfg = client.get("/api/investigations/config").json()
    assert cfg["storage"]["synced"] is True and cfg["storage"]["service"] == "dropbox" and cfg["can_upload"] is True
    assert "Dropbox" in cfg["storage"]["notice"] and "never moved automatically" in cfg["storage"]["notice"]
    r = upload(client, small_video(tmp_path, photos))
    assert r.status_code == 201
    stored = [p for p in synced_dir.rglob("*.mp4")]
    assert len(stored) == 1  # it really is in the synced folder, and nothing was placed anywhere else
    assert not list((tmp_path / "investigations").rglob("*")) if (tmp_path / "investigations").exists() else True


def test_requiring_a_local_folder_refuses_a_synced_one_and_explains_why(client, photos, tmp_path, synced_dir, monkeypatch):
    monkeypatch.setattr(settings, "video_require_local", True)
    cfg = client.get("/api/investigations/config").json()
    assert cfg["can_upload"] is False and "requires a local, unsynced folder" in cfg["upload_blocked_reason"]
    r = upload(client, small_video(tmp_path, photos))
    assert r.status_code == 503 and "requires a local" in r.json()["detail"] and not synced_dir.exists()


def test_the_config_says_who_may_upload_and_why_not(client):
    cfg = client.get("/api/investigations/config").json()
    assert cfg["can_upload"] is True and cfg["upload_blocked_reason"] is None and cfg["sites"] and cfg["computer"] == serverlock.computer()
    rev = TestClient(app)
    rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
    c2 = rev.get("/api/investigations/config").json()
    assert c2["can_upload"] is False and c2["upload_blocked_reason"] == "Only administrators can upload videos."


# ---------------------------------------------------------------- an incomplete or missing synced file
def test_a_half_synced_video_is_never_analysed_or_played_and_the_job_can_be_restarted_when_complete(client, lena, photos, tmp_path):
    enroll(client, "DEMO-1001", lena)
    data = small_video(tmp_path, photos)
    jid = upload(client, data).json()["id"]
    f = next(settings.investigation_dir.rglob("*.mp4"))
    f.write_bytes(data[: len(data) // 2])  # Dropbox has delivered only part of the file
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["video_state"] == "incomplete" and j["video_available"] is False
    assert client.get(f"/api/investigations/{jid}/video").status_code == 409
    videojobs.manager.launcher = inline
    videojobs.manager.tick()
    j = client.get(f"/api/investigations/{jid}").json()
    assert j["status"] == "failed" and "not complete yet" in j["error"] and "Dropbox" in j["error"]
    assert client.get(f"/api/investigations/{jid}/findings").json()["findings"] == []  # nothing was made up from half a video
    f.write_bytes(data)  # the sync finishes
    assert client.post(f"/api/investigations/{jid}/restart").status_code == 200
    videojobs.manager.tick()
    assert client.get(f"/api/investigations/{jid}").json()["status"] == "done"
    assert client.get(f"/api/investigations/{jid}/video").status_code == 200


def test_a_video_that_has_not_synced_to_this_computer_yet_is_reported_missing(client, photos, tmp_path):
    jid = upload(client, small_video(tmp_path, photos)).json()["id"]
    next(settings.investigation_dir.rglob("*.mp4")).unlink()
    assert client.get(f"/api/investigations/{jid}").json()["video_state"] == "missing"
    r = client.get(f"/api/investigations/{jid}/video")
    assert r.status_code == 404 and "may not have synced" in r.json()["detail"]
    assert client.delete(f"/api/investigations/{jid}").status_code == 200  # a missing file never blocks cleaning up


def test_in_a_synced_folder_a_video_the_database_does_not_know_is_never_deleted_but_unfinished_uploads_are(client, photos, tmp_path, synced_dir):
    jid = upload(client, small_video(tmp_path, photos)).json()["id"]
    d = videostore.org_dir(1)
    unknown_video, unfinished = d / ("a" * 32 + ".mp4"), d / ("b" * 32 + ".part")
    for f in (unknown_video, unfinished):
        f.write_bytes(b"x")
        os.utime(f, (time.time() - 7200,) * 2)  # old, e.g. a video whose database record has not synced here yet
    out = videojobs.apply_retention()
    assert unknown_video.exists() and not unfinished.exists() and out["orphans_removed"] == 1
    assert client.get(f"/api/investigations/{jid}").json()["video_available"] is True


# ---------------------------------------------------------------- one server at a time
@pytest.fixture
def shared_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "shared" / "demo.db")
    monkeypatch.setattr(settings, "database_url", "")
    monkeypatch.setattr(settings, "server_lock_enabled", True)
    monkeypatch.setattr(settings, "server_lock_force", False)
    monkeypatch.setattr(settings, "server_lock_stale_s", 300)
    (tmp_path / "shared").mkdir()
    return tmp_path / "shared"


def foreign(path, computer="OTHER-PC", pid=4242, age=5.0):
    path.write_text(json.dumps({"computer": computer, "pid": pid, "started": time.time() - 1000, "heartbeat": serverlock.now() - age}))


def test_the_first_server_takes_the_lock_and_releases_it(shared_db):
    lk = serverlock.Lock()
    lk.acquire()
    held = json.loads(serverlock.lock_path().read_text())
    assert held["computer"] == serverlock.computer() and held["pid"] == os.getpid()
    lk.release()
    assert not serverlock.lock_path().exists()


def test_a_second_computer_cannot_start_while_the_first_is_alive(shared_db):
    foreign(serverlock.lock_path(), age=20)  # a server on another computer was seen 20 seconds ago
    with pytest.raises(serverlock.ServerLockError, match=r"another computer: OTHER-PC.*Only one computer"):
        serverlock.Lock().acquire()
    assert json.loads(serverlock.lock_path().read_text())["computer"] == "OTHER-PC"  # the other server's lock was not touched


def test_a_lock_with_no_heartbeat_for_a_long_time_is_taken_over_with_a_warning(shared_db, caplog):
    foreign(serverlock.lock_path(), age=900)  # that computer stopped (crash, sleep) without releasing it
    lk = serverlock.Lock()
    lk.acquire()
    assert json.loads(serverlock.lock_path().read_text())["computer"] == serverlock.computer()
    assert "abandoned" in caplog.text
    lk.release()


def test_a_stale_threshold_that_tolerates_slow_dropbox_sync(shared_db):
    foreign(serverlock.lock_path(), age=200)  # Dropbox can deliver a heartbeat minutes late: 200 s is still "alive"
    with pytest.raises(serverlock.ServerLockError):
        serverlock.Lock().acquire()


def test_on_the_same_computer_a_running_server_blocks_a_second_one_but_a_dead_one_does_not(shared_db):
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        foreign(serverlock.lock_path(), computer=serverlock.computer(), pid=sleeper.pid, age=1)
        with pytest.raises(serverlock.ServerLockError, match=r"already running on this computer"):
            serverlock.Lock().acquire()
        assert serverlock.pid_alive(sleeper.pid)
    finally:
        sleeper.kill()
        sleeper.wait()
    assert not serverlock.pid_alive(sleeper.pid)
    lk = serverlock.Lock()
    lk.acquire()  # the previous server on this computer is gone: take over
    lk.release()


def test_a_lock_file_that_cannot_be_read_yet_is_respected_while_fresh_and_replaced_when_old(shared_db):
    p = serverlock.lock_path()
    p.write_text("{ partly synced")
    with pytest.raises(serverlock.ServerLockError, match="cannot be read yet"):
        serverlock.Lock().acquire()
    os.utime(p, (time.time() - 600,) * 2)
    lk = serverlock.Lock()
    lk.acquire()
    lk.release()


def test_force_takes_over_deliberately(shared_db, monkeypatch):
    foreign(serverlock.lock_path(), age=1)
    monkeypatch.setattr(settings, "server_lock_force", True)
    lk = serverlock.Lock()
    lk.acquire()
    assert json.loads(serverlock.lock_path().read_text())["computer"] == serverlock.computer()
    lk.release()


def test_a_running_server_refreshes_its_lock_and_stops_itself_if_another_computer_takes_it(shared_db):
    lk = serverlock.Lock()
    lk.acquire()
    first = json.loads(serverlock.lock_path().read_text())["heartbeat"]
    time.sleep(0.05)
    assert lk.beat_once() is True and json.loads(serverlock.lock_path().read_text())["heartbeat"] > first
    lost = []
    lk.lost_handler = lost.append
    foreign(serverlock.lock_path(), age=0)  # Dropbox delivers the other computer's lock over ours
    assert lk.beat_once() is False and lost and "OTHER-PC" in lost[0]
    assert json.loads(serverlock.lock_path().read_text())["computer"] == "OTHER-PC"  # it did not write over the other lock
    lk.release()
    assert serverlock.lock_path().exists()  # and it does not delete a lock that is no longer its own


def test_postgres_needs_no_lock(shared_db, monkeypatch):
    monkeypatch.setattr(settings, "database_url", "postgresql://x/y")
    assert serverlock.lock_path() is None and serverlock.guard_startup() == []


# ---------------------------------------------------------------- is the shared database safe to open
def db(path):
    return contextlib.closing(sqlite3.connect(path))


def make_sqlite(path):
    with db(path) as c:
        c.execute("create table t (x integer)")
        c.execute("insert into t values (1)")
        c.commit()


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def test_an_empty_or_damaged_database_is_refused_and_never_modified(shared_db):
    db = settings.database_path
    db.write_bytes(b"")
    with pytest.raises(serverlock.ServerLockError, match="empty"):
        serverlock.check_database()
    db.write_bytes(b"this is not an sqlite file at all, a half-synced upload" * 40)
    before = sha(db)
    with pytest.raises(serverlock.ServerLockError, match="cannot be opened|integrity"):
        serverlock.check_database()
    assert sha(db) == before
    db.unlink()
    make_sqlite(db)
    serverlock.check_database()  # a healthy database passes
    assert not db.with_name(db.name + "-journal").exists()


def test_signs_of_an_incomplete_sync_are_reported(shared_db):
    make_sqlite(settings.database_path)
    (shared_db / "demo (HP-PC's conflicted copy 2026-10-26).db").write_bytes(b"x")
    (shared_db / "demo.db-journal").write_bytes(b"x")
    found = " | ".join(serverlock.sync_problems())
    assert "conflicted copy" in found and "demo.db-journal" in found


def test_startup_guard_takes_the_lock_reports_warnings_and_a_blocked_start_changes_nothing(shared_db):
    make_sqlite(settings.database_path)
    (shared_db / "demo (conflicted copy).db").write_bytes(b"x")
    warnings = serverlock.guard_startup()
    assert warnings and serverlock.last_warnings == warnings and serverlock.lock_path().exists()
    serverlock.lock.release()
    before = sha(settings.database_path)
    foreign(serverlock.lock_path(), age=3)
    with pytest.raises(serverlock.ServerLockError):
        serverlock.guard_startup()
    assert sha(settings.database_path) == before  # refusing to start left the database exactly as it was


def test_the_real_app_refuses_to_start_while_another_computer_holds_the_database(shared_db):
    foreign(serverlock.lock_path(), age=2)
    with pytest.raises(serverlock.ServerLockError, match="another computer"):
        with TestClient(app):
            pass
    assert not settings.database_path.exists()  # not even created


def test_the_real_app_starts_when_it_can_take_the_lock_and_gives_it_back_on_shutdown(shared_db):
    with TestClient(app):
        assert serverlock.lock_path().exists()
        assert json.loads(serverlock.lock_path().read_text())["pid"] == os.getpid()
    assert not serverlock.lock_path().exists()
    assert settings.database_path.exists()


# ---------------------------------------------------------------- migration
def test_migrations_0010_to_0013_create_the_video_tables_on_top_of_the_existing_schema(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "mig.db")
    monkeypatch.setattr(settings, "database_url", "")
    cwd = os.getcwd()
    os.chdir(BACKEND)
    try:
        cfg = Config(str(BACKEND / "alembic.ini"))
        command.upgrade(cfg, "0009")
        with db(settings.database_path) as c:
            assert not c.execute("select 1 from sqlite_master where name='video_jobs'").fetchone()
        command.upgrade(cfg, "head")
    finally:
        os.chdir(cwd)
    with db(settings.database_path) as c:
        for model in (dbm.VideoJob, dbm.VideoFinding):
            cols = {r[1] for r in c.execute(f"pragma table_info({model.__tablename__})")}
            assert cols == {col.name for col in model.__table__.columns}, model.__tablename__  # migration and model agree
        assert c.execute("select version_num from alembic_version").fetchone()[0] == "0025"  # ..., 0024 sms provider readiness, 0025 alert routing; 0015 recorders, 0016 recorder clip exports, 0017 recording index, 0018 camera groups and officers, 0019 group name key and officer mobile hash, 0020 health incidents, 0021 incident parent link, 0022 self-parent guard, 0023 incident SMS outbox, 0024 provider readiness
        nvr_cols = {r[1] for r in c.execute("pragma table_info(nvr_devices)")}
        assert nvr_cols == {col.name for col in dbm.NvrDevice.__table__.columns}  # 0015 and the model agree
        re_cols = {r[1] for r in c.execute("pragma table_info(recording_exports)")}
        assert re_cols == {col.name for col in dbm.RecordingExport.__table__.columns}  # 0016 and the model agree
        for model in (dbm.RecordingIndex, dbm.RecordingScanState, dbm.NvrDevice):  # 0017 and the models agree
            assert {r[1] for r in c.execute(f"pragma table_info({model.__tablename__})")} == {col.name for col in model.__table__.columns}, model.__tablename__
        for model in (dbm.CameraGroup, dbm.CameraGroupMember, dbm.Officer, dbm.OfficerAssignment):  # 0018 + 0019 and the models agree
            assert {r[1] for r in c.execute(f"pragma table_info({model.__tablename__})")} == {col.name for col in model.__table__.columns}, model.__tablename__
        assert any("uq_camera_group_members_camera" in (r[0] or "") for r in c.execute("select sql from sqlite_master where name='camera_group_members'"))  # one camera = one group in the database
        for model in (dbm.NotificationSwitch,):  # 0024: the sending switch table, which the migration leaves EMPTY (no row = paused)
            assert {r[1] for r in c.execute(f"pragma table_info({model.__tablename__})")} == {col.name for col in model.__table__.columns}, model.__tablename__
            assert c.execute(f"select count(*) from {model.__tablename__}").fetchone()[0] == 0
        for model in (dbm.NotificationOutbox,):  # 0023 and the model agree (the officers table, with its two role columns, is compared above)
            assert {r[1] for r in c.execute(f"pragma table_info({model.__tablename__})")} == {col.name for col in model.__table__.columns}, model.__tablename__
        assert any("uq_outbox_dedupe" in (r[0] or "") for r in c.execute("select sql from sqlite_master where name='notification_outbox'"))  # one message per incident, kind and officer
        for model in (dbm.HealthIncident, dbm.HealthIncidentEvent):  # 0020 and the models agree
            assert {r[1] for r in c.execute(f"pragma table_info({model.__tablename__})")} == {col.name for col in model.__table__.columns}, model.__tablename__
        assert any("closed_at IS NULL" in (r[0] or "") for r in c.execute("select sql from sqlite_master where name='uq_health_incident_open'"))  # one OPEN incident per subject and fault type
        assert "parent_incident_id" in {r[1] for r in c.execute("pragma table_info(health_incidents)")}  # 0021: recorder outage -> camera incident link
        assert {r[0] for r in c.execute("select name from sqlite_master where type='trigger'")} >= {"trg_health_incident_no_self_parent_ins", "trg_health_incident_no_self_parent_upd"}  # 0022
        ddl = " ".join(r[0] or "" for r in c.execute("select sql from sqlite_master where tbl_name in ('camera_groups', 'officers')"))
        assert "uq_camera_groups_org_name_key" in ddl and "uq_officers_org_mobile" in ddl  # 0019: names unique ignoring case, numbers unique per organisation
        cam_cols = {r[1] for r in c.execute("pragma table_info(cameras)")}
        assert {"district_verified_at", "district_verified_by"} <= cam_cols  # 0014 adds both, and the model agrees
        assert cam_cols == {col.name for col in dbm.Camera.__table__.columns}


def test_starting_the_app_on_an_existing_database_adds_the_video_tables_and_keeps_its_data(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    monkeypatch.setattr(settings, "database_path", db)
    monkeypatch.setattr(settings, "database_url", "")
    dbm.init_engine(db)
    org = dbm.ensure_default_org()
    with dbm.session_factory(org_id=org) as s:
        dbm.seed(s)
    dbm._engine.dispose()
    with contextlib.closing(sqlite3.connect(db)) as c:  # make it look like a database from before this feature
        c.execute("drop table video_findings")
        c.execute("drop table video_jobs")
        c.commit()
        before = c.execute("select count(*) from students").fetchone()[0]
    assert before > 0
    dbm.init_engine(db)  # what the server does at start
    with contextlib.closing(sqlite3.connect(db)) as c:
        assert c.execute("select count(*) from students").fetchone()[0] == before  # nothing was reset
        assert c.execute("select 1 from sqlite_master where name='video_jobs'").fetchone()
