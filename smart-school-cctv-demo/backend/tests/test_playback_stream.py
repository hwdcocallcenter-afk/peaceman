"""Browser playback of recorder footage: play, pause, seek, speed, several cameras in step, limits and secrecy.

HARDWARE: none. The 'recorder' here is a fake video capture that hands out numbered pictures and remembers the addresses it was asked to open.
Passing proves the control logic; it does NOT prove that a real recorder accepts the playback address, the time format or step-seeking.
"""
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import playback_stream as ps
from app.config import settings
from app.main import app
from test_live import wait_for
from test_recorder_playback import MockAdapter, rec, script  # noqa: F401
from test_tenant_isolation import client_b, tenants  # noqa: F401

PW = "pw-test-1"
START = "2026-10-31T05:00:00Z"   # 08:00 on the recorder's clock (UTC+3)


class FakeCap:
    opened: list = []
    refuse = False

    def __init__(self, url):
        type(self).opened.append(url)
        self.url, self.n, self.ok = url, 0, not type(self).refuse

    def isOpened(self):
        return self.ok

    def read(self):
        self.n += 1
        time.sleep(0.002)
        return True, np.full((48, 64, 3), (self.n * 9) % 255, np.uint8)

    def get(self, prop):
        return 100.0

    def release(self):
        pass


@pytest.fixture
def play(rec, client, monkeypatch):  # noqa: F811
    FakeCap.opened, FakeCap.refuse = [], False
    monkeypatch.setattr(ps, "open_capture", FakeCap)
    monkeypatch.setattr(ps, "TICK_S", 0.05)
    monkeypatch.setattr(settings, "playback_idle_s", 30)
    yield client, rec
    ps.manager.close_all()


def open_group(client, rid, channels=(1,), start=START, speed=1.0):
    r = client.post(f"/api/nvr/devices/{rid}/playback", json={"channels": list(channels), "start": start, "speed": speed})
    assert r.status_code == 200, r.text
    return r.json()


def status(client, gid):
    return client.get(f"/api/nvr/playback/{gid}").json()


def frames(client, gid):
    return [p["frames"] for p in status(client, gid)["players"]]


def control(client, gid, **body):
    r = client.post(f"/api/nvr/playback/{gid}/control", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_group_of_cameras_plays_and_each_gets_its_own_picture(play):
    c, rid = play
    g = open_group(c, rid, (1, 2))
    assert [p["channel"] for p in g["players"]] == [1, 2] and "Not yet verified" in g["note"]
    assert wait_for(lambda: all(f > 3 for f in frames(c, g["group"])), 10)
    for p in status(c, g["group"])["players"]:
        r = c.get(f"/api/nvr/playback/{g['group']}/{p['id']}/frame")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers["cache-control"] == "no-store"
        assert cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR).shape[:2] == (48, 64)
    urls = {u.split("channel=")[1].split("&")[0]: u for u in FakeCap.opened}
    assert set(urls) == {"1", "2"}
    assert all("starttime=2026_10_31_08_00_00" in u for u in urls.values()), "the recorder is asked in ITS clock (UTC+3), not UTC"
    assert all(f"admin:{PW}@" in u for u in urls.values()), "the server adds the login itself"
    assert PW not in str(g) and PW not in str(status(c, g["group"]))


def test_pause_holds_the_picture_and_play_continues(play):
    c, rid = play
    gid = open_group(c, rid)["group"]
    assert wait_for(lambda: frames(c, gid)[0] > 3, 10)
    assert control(c, gid, action="pause")["players"][0]["state"] == "paused"
    time.sleep(0.3)
    held = frames(c, gid)[0]
    time.sleep(0.4)
    assert frames(c, gid)[0] == held, "no new pictures while paused"
    control(c, gid, action="play")
    assert wait_for(lambda: frames(c, gid)[0] > held + 3, 10)
    assert len(FakeCap.opened) >= 2, "play opens the recording again at the remembered position"


def test_seek_moves_every_camera_in_the_group_to_the_same_time(play):
    c, rid = play
    gid = open_group(c, rid, (1, 2, 3))["group"]
    assert wait_for(lambda: all(f > 2 for f in frames(c, gid)), 10)
    FakeCap.opened.clear()
    control(c, gid, action="seek", position="2026-10-31T06:30:00Z")   # 09:30 recorder time
    assert wait_for(lambda: len(FakeCap.opened) >= 3, 10)
    assert {u.split("channel=")[1].split("&")[0] for u in FakeCap.opened} == {"1", "2", "3"}
    assert all("starttime=2026_10_31_09_30" in u for u in FakeCap.opened[:3])
    positions = [p["position"] for p in status(c, gid)["players"]]
    assert all(p.startswith("2026-10-31T06:30") for p in positions), positions


def test_fast_speed_steps_forward_and_slow_speed_is_accepted(play):
    c, rid = play
    gid = open_group(c, rid)["group"]
    assert wait_for(lambda: frames(c, gid)[0] > 2, 10)
    control(c, gid, action="speed", speed=8)
    assert wait_for(lambda: status(c, gid)["players"][0]["position"] > "2026-10-31T05:00:30", 10), "8x jumps 8 x TICK per step"
    assert status(c, gid)["players"][0]["speed"] == 8
    assert len(FakeCap.opened) > 3, "each step re-opens the recording at the new time"
    assert control(c, gid, action="speed", speed=0.5)["players"][0]["speed"] == 0.5
    assert c.post(f"/api/nvr/playback/{gid}/control", json={"action": "speed", "speed": 3}).status_code == 422
    assert c.post(f"/api/nvr/playback/{gid}/control", json={"action": "seek"}).status_code == 422


def test_a_refused_opening_is_reported_once_and_never_retried_by_itself(play):
    c, rid = play
    FakeCap.refuse = True
    gid = open_group(c, rid)["group"]
    assert wait_for(lambda: status(c, gid)["players"][0]["state"] == "error", 10)
    p = status(c, gid)["players"][0]
    assert "did not open the recording" in p["message"] and PW not in p["message"]
    n = len(FakeCap.opened)
    time.sleep(0.6)
    assert len(FakeCap.opened) == n == 1, "no retry loop: a recorder's login is never hammered"
    FakeCap.refuse = False
    control(c, gid, action="play")
    assert wait_for(lambda: status(c, gid)["players"][0]["state"] == "playing", 10), "pressing Play tries again"


def test_the_number_of_streams_is_limited_and_idle_players_are_closed(play, monkeypatch):
    c, rid = play
    monkeypatch.setattr(settings, "playback_max_sessions", 2)
    open_group(c, rid, (1, 2))
    r = c.post(f"/api/nvr/devices/{rid}/playback", json={"channels": [3], "start": START})
    assert r.status_code == 409 and "At most 2" in r.json()["detail"]
    ps.manager.close_all()
    monkeypatch.setattr(settings, "playback_idle_s", 0.3)
    open_group(c, rid)
    time.sleep(1.2)   # nobody polls
    assert [p for p in ps.manager.players.values() if p.is_alive()] == []
    assert c.post(f"/api/nvr/devices/{rid}/playback", json={"channels": [1, 1], "start": START}).status_code == 422


def test_closing_a_group_stops_it_and_forgets_it(play):
    c, rid = play
    gid = open_group(c, rid)["group"]
    assert c.delete(f"/api/nvr/playback/{gid}").status_code == 200
    assert c.get(f"/api/nvr/playback/{gid}").status_code == 404
    assert c.post(f"/api/nvr/playback/{gid}/control", json={"action": "pause"}).status_code == 404


def test_a_recorder_that_cannot_play_says_so_and_a_channel_must_exist(play):
    c, rid = play
    MockAdapter.unsupported = {"browser_playback"}
    r = c.post(f"/api/nvr/devices/{rid}/playback", json={"channels": [1], "start": START})
    assert r.status_code == 501 and "does not support" in r.json()["detail"]
    MockAdapter.unsupported = set()
    assert c.post(f"/api/nvr/devices/{rid}/playback", json={"channels": [0], "start": START}).status_code == 422
    assert c.post(f"/api/nvr/devices/{rid}/playback", json={"channels": [1], "start": "yesterday"}).status_code == 422


def test_only_administrators_and_only_their_own_organization(play, client_b, tenants):  # noqa: F811
    c, rid = play
    gid = open_group(c, rid)["group"]
    assert client_b.get(f"/api/nvr/playback/{gid}").status_code == 404, "another organization cannot see or steer this playback"
    assert client_b.post(f"/api/nvr/playback/{gid}/control", json={"action": "pause"}).status_code == 404
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    h = {"x-csrf-token": rev.get("/api/auth/me").json().get("csrf_token", "")}
    assert rev.post(f"/api/nvr/devices/{rid}/playback", json={"channels": [1], "start": START}, headers=h).status_code == 403
    assert rev.get(f"/api/nvr/playback/{gid}", headers=h).status_code == 403
    assert TestClient(app).get(f"/api/nvr/playback/{gid}").status_code in (401, 403)
    audit = " ".join(f"{a['action']} {a['detail']}" for a in c.get("/api/audit?limit=200").json())
    assert "recorder playback opened" in audit and PW not in audit
