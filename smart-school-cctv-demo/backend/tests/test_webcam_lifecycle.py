"""Browser webcam lifecycle (CAM-05). The state shown is decided by frames that really reach the server, never by a status flag.

Regression for: the browser showed the webcam but the card said DISCONNECTED / "no frames are reaching the server".
Cause 1: pressing Start while a stale "online" flag existed (closed page, restart) was not treated as a fresh start, so the first
answer was DISCONNECTED. Cause 2 (browser side, see frontend/tests/webcam_frames.test.ts): the card never re-read the state once
frames began to arrive. Time is a fake clock here, so no test waits.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import db as dbm
from app import health
from app.db import Camera
from app.main import app
from conftest import img


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1_800_000_000.0}
    monkeypatch.setattr(health, "clock", lambda: t["now"])
    health.reset_all_trackers()
    return t


def cam5(c):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == "CAM-05")


def put(c, status):
    return c.put(f"/api/cameras/{cam5(c)['id']}", json={"status": status})


def frame(c, data, source="live"):
    return c.post("/api/recognize", data={"camera_id": cam5(c)["id"], "input_source": source}, files=img("f.jpg", data))


def db_status():
    with dbm.session_factory(system=True) as s:
        return s.scalars(select(Camera.status).where(Camera.code == "CAM-05")).first()


def set_db_status(value):
    with dbm.session_factory(system=True) as s:
        s.execute(update(Camera).where(Camera.code == "CAM-05").values(status=value))
        s.commit()


def test_start_while_a_stale_online_flag_exists_is_a_fresh_start_not_an_instant_disconnect(client, clock):
    set_db_status("online")  # a page was closed without Stop: the flag survived, nothing is sending frames
    health.reset_all_trackers()
    assert cam5(client)["source_state"] == "DISCONNECTED"  # honest: flagged online but nothing is delivering
    assert put(client, "online").status_code == 200  # the operator presses Start
    c = cam5(client)
    assert c["source_state"] == "LIVE" and c["last_frame_at"] is None  # start-up grace; no frame has been claimed
    clock["now"] += 16  # the grace period ends and no picture ever arrived
    assert cam5(client)["source_state"] == "DISCONNECTED"  # never a false LIVE


def test_frames_that_really_arrive_make_it_live_and_silence_makes_it_disconnected(client, clock, lena):
    put(client, "online")
    assert frame(client, lena).status_code == 200
    c = cam5(client)
    assert c["source_state"] == "LIVE" and c["last_frame_at"]
    clock["now"] += 10
    assert cam5(client)["source_state"] == "LIVE"  # still fresh
    clock["now"] += 15  # 25 s without a frame
    c = cam5(client)
    assert c["source_state"] == "DISCONNECTED" and "no frames are reaching the server" in c["source_message"]
    assert frame(client, lena).status_code == 200 and cam5(client)["source_state"] == "LIVE"  # frames resume: live again


def test_frames_from_before_a_restart_of_the_webcam_never_count_as_new(client, clock, lena):
    put(client, "online")
    frame(client, lena)
    assert cam5(client)["last_frame_at"]
    put(client, "offline")
    clock["now"] += 3  # Start again only 3 s later: the old frame is still "fresh" by the clock
    put(client, "online")
    assert cam5(client)["last_frame_at"] is None  # the earlier session's frame is forgotten
    clock["now"] += 16
    assert cam5(client)["source_state"] == "DISCONNECTED"  # the old frame cannot keep it LIVE


def test_stop_is_immediate_and_late_frames_cannot_revive_it(client, clock, lena):
    put(client, "online")
    frame(client, lena)
    assert put(client, "offline").status_code == 200
    c = cam5(client)
    assert c["source_state"] == "DISCONNECTED" and c["status"] == "offline"
    before = c["last_frame_at"]
    assert frame(client, lena).status_code == 200  # a picture still in flight when Stop was pressed
    c = cam5(client)
    assert c["source_state"] == "DISCONNECTED" and c["last_frame_at"] == before and c["status"] == "offline"


def test_manual_test_images_are_not_camera_frames(client, clock, lena):
    put(client, "online")
    assert frame(client, lena, source="lab-test").status_code == 200
    assert cam5(client)["last_frame_at"] is None  # only live frames prove the camera is delivering


def test_only_an_administrator_can_send_frames_and_the_endpoint_needs_a_login(client, lena):
    put(client, "online")
    anon = TestClient(app)
    assert anon.post("/api/recognize", data={"camera_id": cam5(client)["id"], "input_source": "live"}, files=img("f.jpg", lena)).status_code == 401
    rv = TestClient(app)
    assert rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert rv.post("/api/recognize", data={"camera_id": cam5(client)["id"], "input_source": "live"}, files=img("f.jpg", lena)).status_code == 403
    assert cam5(client)["last_frame_at"] is None


def test_a_restart_clears_a_stale_online_flag(client):
    set_db_status("online")
    assert db_status() == "online"
    with TestClient(app):  # starting the app again: no browser is sending frames after a restart
        assert db_status() == "offline"
