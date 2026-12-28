"""Registered recorders: one login entered once, the recorder's own channel list (Dahua web API), status, edit, remove, and secrecy.

HARDWARE: none. The recorder's web API is a small HTTP server on 127.0.0.1 that answers like a Dahua NVR and checks the Digest login itself; the
RTSP side is the fake recorder of test_nvr_discovery. No physical NVR was contacted.
"""
import hashlib
import http.server
import json
import logging
import re
import threading

import pytest
import sqlalchemy

from app import camerasetup, crypto, nvr
from app import db as dbm
from app.db import AuditLog, Camera, NvrDevice
from test_live import camera  # noqa: F401
from test_nvr_discovery import PW, USER, legacy_duplicates, nvr_env, put_source  # noqa: F401

REALM, NONCE = "Login to 8D0E1A2B3C4D", "feedfacecafebeef"


def md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class DahuaWeb:
    """Answers the four API calls the app uses. states: {channel0: "Connected" | "Disconnected" | "Unconnect"}."""

    def __init__(self, count=8, states=None, titles=None, mode="ok"):
        self.count, self.states, self.titles, self.mode, self.logins, self.paths = count, states or {}, titles or {}, mode, 0, []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.paths.append(self.path)
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Digest "):
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", f'Digest realm="{REALM}", qop="auth", nonce="{NONCE}", opaque=""')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                outer.logins += 1
                f = dict(re.findall(r'(\w+)="?([^",]*)"?', auth[7:]))
                ha1, ha2 = md5(f"{USER}:{REALM}:{PW}"), md5(f"GET:{f.get('uri')}")
                good = outer.mode != "locked" and f.get("username") == USER and f.get("uri") == self.path and \
                    f.get("response") == md5(f"{ha1}:{NONCE}:{f.get('nc')}:{f.get('cnonce')}:auth:{ha2}")
                if not good:
                    return self.reply(401, "")
                if outer.mode == "noapi":
                    return self.reply(404, "Error")
                p = self.path
                if p.startswith("/cgi-bin/magicBox.cgi?action=getDeviceType"):
                    return self.reply(200, "type=DHI-NVR4108HS\r\n")
                if "MaxRemoteInputChannels" in p:
                    return self.reply(200, f"table.MaxRemoteInputChannels={outer.count}\r\n")
                if "ChannelTitle" in p:
                    return self.reply(200, "".join(f"table.ChannelTitle[{i}].Name={t}\r\n" for i, t in outer.titles.items()))
                if "getCameraState" in p:
                    return self.reply(200, "".join(f"states[{i}].channel={i}\r\nstates[{i}].connectionState={s}\r\n" for i, s in outer.states.items()))
                return self.reply(404, "Error")

            def reply(self, code, text):
                b = text.encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def web():
    made = []

    def make(**kw):
        w = DahuaWeb(**kw)
        made.append(w)
        return w
    yield make
    for w in made:
        w.stop()


def add(c, rec, w, **kw):
    body = {"name": "Main NVR", "host": "127.0.0.1", "port": rec.port, "http_port": w.port, "username": USER, "password": PW, **kw}
    return c.post("/api/nvr/devices", json=body)


def no_secret(*texts):
    return all(PW not in t and "N0t" not in t for t in texts)


# ---------------------------------------------------------------- register once
def test_a_recorder_is_registered_once_and_its_password_is_never_returned(nvr_env, web, caplog):
    caplog.set_level(logging.DEBUG)
    c, rec, w = nvr_env, nvr_env.make(), web()
    r = add(c, rec, w)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["has_password"] is True and "password" not in d and d["status"] == "unknown"
    assert add(c, rec, w, name="Again").status_code == 409, "the same recorder cannot be registered twice"
    listing = c.get("/api/nvr/devices")
    with dbm.session_factory(system=True) as s:
        raw = s.scalar(sqlalchemy.select(NvrDevice)).password_enc
        audit = " ".join(f"{a.action} {a.detail}" for a in s.scalars(sqlalchemy.select(AuditLog)))
    assert "N0t" not in raw and crypto.decrypt_text(raw) == PW
    assert "recorder Main NVR added" in audit
    assert no_secret(r.text, listing.text, audit, caplog.text)


def test_only_administrators_manage_recorders(nvr_env, web):
    from fastapi.testclient import TestClient
    from app.main import app
    c, rec, w = nvr_env, nvr_env.make(), web()
    did = add(c, rec, w).json()["id"]
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    h = {"x-csrf-token": rev.get("/api/auth/me").json().get("csrf_token", "")}
    assert rev.get("/api/nvr/devices").status_code == 200, "everyone may see the device tree"
    assert no_secret(rev.get("/api/nvr/devices").text)
    for method, url in (("post", "/api/nvr/devices"), ("post", f"/api/nvr/devices/{did}/discover"), ("post", f"/api/nvr/devices/{did}/check"),
                        ("put", f"/api/nvr/devices/{did}"), ("delete", f"/api/nvr/devices/{did}")):
        assert getattr(rev, method)(url, headers=h, **({"json": {}} if method != "delete" else {})).status_code in (403, 422), url
    assert w.logins == 0


# ---------------------------------------------------------------- the recorder's own channel list
def test_discovery_lists_every_channel_the_recorder_reports_with_its_state(nvr_env, web):
    c, rec, w = nvr_env, nvr_env.make(), web(count=16, states={0: "Connected", 1: "Connected", 2: "Disconnected", 3: "Unconnect"},
                                            titles={0: "Main Gate", 1: "Hall"})
    legacy_duplicates(rec)  # CAM-01 and CAM-02 already show channel 1
    did = add(c, rec, w).json()["id"]
    r = c.post(f"/api/nvr/devices/{did}/discover").json()
    assert r["ok"] is True and r["device"]["channel_count"] == 16 and "16 channels" in r["message"]
    ch = r["device"]["channels"]
    assert [x["channel"] for x in ch] == list(range(1, 17)), "all 16, not a fixed 8"
    assert [x["state"] for x in ch[:5]] == ["online", "online", "offline", "empty", "unknown"]
    assert ch[0]["title"] == "Main Gate" and ch[0]["camera"]["code"] == "CAM-01"
    assert ch[2]["camera"] is None
    assert r["device"]["status"] == "online"
    assert no_secret(json.dumps(r))


def test_a_refused_login_is_tried_once_and_then_not_again_for_a_while(nvr_env, web):
    c, rec, w = nvr_env, nvr_env.make(), web(mode="locked")
    did = add(c, rec, w).json()["id"]
    r = c.post(f"/api/nvr/devices/{did}/discover").json()
    assert r["ok"] is False and r["stage"] == "auth" and "refused the login" in r["message"]
    assert r["device"]["status"] == "login_refused" and w.logins == 1
    again = c.post(f"/api/nvr/devices/{did}/discover").json()
    assert again["blocked"] is True and w.logins == 1, "no second login attempt"
    assert c.post("/api/nvr/probe", json={"nvr_id": did, "channel": 1}).json()["status"] == "not_tested", "the RTSP side is blocked too"
    assert rec.logins == 0


def test_without_the_web_api_the_real_error_is_shown_and_no_channel_is_invented(nvr_env, web):
    c, rec, w = nvr_env, nvr_env.make(), web(mode="noapi")
    did = add(c, rec, w).json()["id"]
    r = c.post(f"/api/nvr/devices/{did}/discover").json()
    assert r["ok"] is False and r["stage"] == "api" and "HTTP 404" in r["message"]
    assert r["device"]["channel_count"] is None and r["device"]["channels"] == []


def test_an_unreachable_web_port_is_reported(nvr_env, web):
    c, rec = nvr_env, nvr_env.make()
    w = web()
    w.stop()
    did = add(c, rec, w).json()["id"]
    r = c.post(f"/api/nvr/devices/{did}/check").json()
    # One failed check is reported and stored as last known, but the live status waits for RECORDER_DOWN_AFTER (2) failures before saying "unreachable"
    assert r["ok"] is False and r["device"]["last_known"]["status"] == "unreachable" and r["device"]["status"] == "unknown"
    assert r["device"]["connection"]["consecutive_failures"] == 1
    r = c.post(f"/api/nvr/devices/{did}/check").json()
    assert r["device"]["status"] == "unreachable" and r["device"]["connection"]["state"] == "unreachable"


def test_check_logs_in_once_and_marks_the_recorder_online(nvr_env, web):
    c, rec, w = nvr_env, nvr_env.make(), web()
    did = add(c, rec, w).json()["id"]
    r = c.post(f"/api/nvr/devices/{did}/check").json()
    assert r["ok"] is True and r["device"]["status"] == "online" and w.logins == 1 and r["device"]["last_checked_at"]


# ---------------------------------------------------------------- channels of a registered recorder, without typing a login
def test_channels_are_tested_and_mapped_with_the_registered_login_and_existing_cameras_are_not_rewritten(nvr_env, web):
    c, rec, w = nvr_env, nvr_env.make(), web(count=4, states={0: "Connected", 1: "Connected", 2: "Connected", 3: "Unconnect"})
    legacy_duplicates(rec)
    put_source(f"rtsp://{USER}:{camerasetup.quote(PW, safe='')}@127.0.0.1:{rec.port}/cam/realmonitor?channel=3&subtype=0", "CAM-02")  # as on site
    did = add(c, rec, w).json()["id"]
    c.post(f"/api/nvr/devices/{did}/discover")
    for n in (1, 2, 3):
        assert c.post("/api/nvr/probe", json={"nvr_id": did, "channel": n}).json()["status"] == "available"
    dev = c.get("/api/nvr/devices").json()[0]
    assert [x.get("picture") for x in dev["channels"][:3]] == ["available"] * 3
    assert dev["cameras"]["1"]["code"] == "CAM-01" and dev["cameras"]["3"]["code"] == "CAM-02"
    with dbm.session_factory(system=True) as s:
        before = s.scalar(sqlalchemy.select(Camera).where(Camera.code == "CAM-02")).source_url_enc
    branch = c.get("/api/branches").json()[0]["id"]
    maps = [{"channel": 1, "camera_id": camera(c, "CAM-01")["id"]}, {"channel": 3, "camera_id": camera(c, "CAM-02")["id"]},
            {"channel": 2, "new_camera": {"code": "CAM-06", "name": "Hall", "branch_id": branch, "district": "Hodan"}}]
    r = c.post("/api/nvr/apply", json={"nvr_id": did, "confirm": True, "mappings": maps})
    assert r.status_code == 200, r.text
    assert [x["code"] for x in r.json()] == ["CAM-06"], "CAM-01 and CAM-02 already showed their channels: left untouched, not restarted"
    with dbm.session_factory(system=True) as s:
        assert s.scalar(sqlalchemy.select(Camera).where(Camera.code == "CAM-02")).source_url_enc == before
        new = s.scalar(sqlalchemy.select(Camera).where(Camera.code == "CAM-06"))
        assert camerasetup._split(crypto.decrypt_text(new.source_url_enc))[3:] == ("/cam/realmonitor?channel=2&subtype=0", USER, PW)
        assert new.district == "Hodan" and new.district_verified_at is None, "a district label, never confirmed automatically"
    assert c.post("/api/nvr/probe", json={"nvr_id": did, "channel": 4}).json()["status"] in ("available", "no_picture")


def test_changing_the_recorder_login_moves_its_cameras_and_keeps_their_channel_and_stream(nvr_env, web):
    c, rec, w = nvr_env, nvr_env.make(), web()
    put_source(f"rtsp://{USER}:{camerasetup.quote(PW, safe='')}@127.0.0.1:{rec.port}/cam/realmonitor?channel=5&subtype=1", "CAM-03")
    did = add(c, rec, w).json()["id"]
    r = c.put(f"/api/nvr/devices/{did}", json={"password": "New-Pw#2"})
    assert r.status_code == 200 and no_secret(r.text) and "New-Pw" not in r.text
    with dbm.session_factory(system=True) as s:
        url = crypto.decrypt_text(s.scalar(sqlalchemy.select(Camera).where(Camera.code == "CAM-03")).source_url_enc)
        audit = " ".join(f"{a.action} {a.detail}" for a in s.scalars(sqlalchemy.select(AuditLog)))
    assert camerasetup._split(url)[3:] == ("/cam/realmonitor?channel=5&subtype=1", USER, "New-Pw#2"), "same channel, same (sub) stream, new password"
    assert "1 camera(s) moved" in audit and "New-Pw" not in audit
    assert c.put(f"/api/nvr/devices/{did}", json={"name": "  "}).status_code == 422


def test_a_disconnected_recorder_is_not_contacted_and_removing_it_keeps_the_cameras(nvr_env, web):
    c, rec, w = nvr_env, nvr_env.make(), web()
    legacy_duplicates(rec)
    did = add(c, rec, w).json()["id"]
    assert c.put(f"/api/nvr/devices/{did}", json={"enabled": False}).json()["status"] == "disabled"
    assert c.post(f"/api/nvr/devices/{did}/discover").status_code == 409
    assert c.post("/api/nvr/probe", json={"nvr_id": did, "channel": 1}).status_code == 409
    assert w.logins == 0 and rec.logins == 0
    before = {x["code"]: x for x in c.get("/api/cameras").json()}
    assert c.delete(f"/api/nvr/devices/{did}").status_code == 200
    assert c.get("/api/nvr/devices").json() == []
    after = {x["code"]: x for x in c.get("/api/cameras").json()}
    assert after == before, "removing the recorder record never touches a camera"
