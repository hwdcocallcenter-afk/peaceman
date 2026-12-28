"""One recorder, many channels: discovery, mapping, duplicate protection, login failure and password secrecy.

HARDWARE: none. The recorder is a small RTSP server on 127.0.0.1 that checks the Digest login itself (same scheme as a Dahua recorder); the
picture of each channel is a different solid colour supplied in place of the video decoder. No physical NVR was contacted, so nothing here
proves that the real recorder's eight channels work.
"""
import hashlib
import logging
import re
import socket
import threading

import numpy as np
import pytest

from app import camerasetup, crypto, live, nvr
from app import db as dbm
from app.config import settings
from app.db import AuditLog, Camera
from test_live import camera  # noqa: F401

USER, PW, REALM, NONCE = "admin", "N0t/A@Real#Pw%1", "Login to 8D0E1A2B3C4D", "0123456789abcdef0123456789abcdef"


def md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class Recorder:
    """RTSP DESCRIBE with Digest login. `missing` channels answer 404 after a good login; mode "locked" refuses every login."""

    def __init__(self, missing=(), mode="ok", silent=()):
        self.missing, self.mode, self.logins, self.channels_asked, self.silent = set(missing), mode, 0, [], set(silent)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self):
        self.srv.close()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        buf = b""
        try:
            while True:
                d = c.recv(65536)
                if not d:
                    return
                buf += d
                while b"\r\n\r\n" in buf:
                    req, _, buf = buf.partition(b"\r\n\r\n")
                    t = req.decode("latin1")
                    method, uri, _v = t.split("\r\n")[0].split(" ")
                    cseq = re.search(r"CSeq: (\d+)", t).group(1)

                    def reply(code, text, extra="", body=""):
                        head = f"RTSP/1.0 {code} {text}\r\nCSeq: {cseq}\r\n{extra}"
                        if body:
                            head += f"Content-Type: application/sdp\r\nContent-Length: {len(body)}\r\n"
                        c.sendall((head + "\r\n" + body).encode())
                    if method == "OPTIONS":
                        reply(200, "OK", "Public: OPTIONS, DESCRIBE\r\n")
                        continue
                    if int(re.search(r"channel=(\d+)", uri).group(1)) in self.silent:  # a busy recorder: connection open, no answer
                        continue
                    m = re.search(r"Authorization: Digest (.*)", t)
                    if not m:
                        reply(401, "Unauthorized", f'WWW-Authenticate: Digest realm="{REALM}", nonce="{NONCE}"\r\n')
                        continue
                    self.logins += 1
                    f = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
                    good = self.mode == "ok" and f.get("username") == USER and f.get("response") == md5(f"{md5(f'{USER}:{REALM}:{PW}')}:{NONCE}:{md5(f'DESCRIBE:{f['uri']}')}")
                    if not good:
                        reply(401, "Unauthorized", f'WWW-Authenticate: Digest realm="{REALM}", nonce="{NONCE}"\r\n')
                        continue
                    ch = int(re.search(r"channel=(\d+)", uri).group(1))
                    self.channels_asked.append(ch)
                    if ch in self.missing:
                        reply(404, "Not Found")
                    else:
                        reply(200, "OK", body="v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n")
        except OSError:
            pass
        finally:
            c.close()


class FakeCap:
    def __init__(self, ch, picture=True):
        self.ch, self.picture = ch, picture

    def isOpened(self):
        return True

    def read(self):
        if not self.picture:
            return False, None
        img = np.zeros((120, 160, 3), np.uint8)
        img[:, :] = ((ch := self.ch) * 29 % 256, ch * 53 % 256, 255 - ch * 17)
        img[10 + ch * 5, 10:40] = 255
        return True, img

    def release(self):
        pass


@pytest.fixture
def nvr_env(client, monkeypatch):
    made = []
    monkeypatch.setattr(settings, "camera_test_timeout_s", 2)
    monkeypatch.setattr(nvr, "_blocked", {})
    monkeypatch.setattr(nvr, "_reviewed", {})
    monkeypatch.setattr(nvr, "_busy", set())
    synced = []
    monkeypatch.setattr(live.manager, "sync", lambda restart=(): synced.append(tuple(restart)))
    no_picture = set()
    monkeypatch.setattr(live, "open_stream", lambda url: FakeCap(int(re.search(r"channel=(\d+)", url).group(1)), int(re.search(r"channel=(\d+)", url).group(1)) not in no_picture))

    def make(**kw):
        r = Recorder(**kw)
        made.append(r)
        return r
    client.make, client.synced, client.no_picture = make, synced, no_picture
    yield client
    for r in made:
        r.stop()


def put_source(url, code):
    """Store an address the way an older version did, bypassing the new duplicate guard (so legacy duplicates can be set up)."""
    with dbm.session_factory(system=True) as s:
        cam = s.scalar(__import__("sqlalchemy").select(Camera).where(Camera.code == code))
        cam.source_type, cam.source_url_enc, cam.status = "ip", crypto.encrypt_text(url), "offline"
        s.commit()


def legacy_duplicates(rec):
    """The reported state: CAM-01 and CAM-02 both on channel 1, with the saved login."""
    with dbm.session_factory(system=True) as s:   # the installation in use: CAM-03 and CAM-04 are not connected yet
        for cam in s.scalars(__import__("sqlalchemy").select(Camera).where(Camera.code.in_(("CAM-03", "CAM-04")))):
            cam.source_type, cam.source_url_enc, cam.status = "none", None, "offline"
        s.commit()
    for code in ("CAM-01", "CAM-02"):
        put_source(f"rtsp://{USER}:{camerasetup.quote(PW, safe='')}@127.0.0.1:{rec.port}/cam/realmonitor?channel=1&subtype=0", code)


def login(rec):
    return {"host": "127.0.0.1", "port": rec.port, "username": USER}   # no password: the saved one is reused


def probe(c, rec, n):
    r = c.post("/api/nvr/probe", json={**login(rec), "channel": n})
    assert r.status_code == 200, r.text
    return r.json()


def branch_ids(c):
    return [b["id"] for b in c.get("/api/branches").json()]


def sources(c):
    out = {}
    with dbm.session_factory(system=True) as s:
        for cam in s.scalars(__import__("sqlalchemy").select(Camera)):
            out[cam.code] = camerasetup.stream_identity(crypto.decrypt_text(cam.source_url_enc)) if cam.source_url_enc and cam.source_type == "ip" else None
    return out


# ---------------------------------------------------------------- discovery
def test_every_channel_is_tested_on_its_own_and_gets_its_own_picture(nvr_env):
    c = nvr_env
    rec = c.make(missing={7})
    c.no_picture.add(6)
    legacy_duplicates(rec)
    res = {n: probe(c, rec, n) for n in range(1, 9)}   # one request after another
    assert [res[n]["status"] for n in range(1, 9)] == ["available"] * 5 + ["no_picture", "no_stream", "available"]
    assert rec.channels_asked == [1, 2, 3, 4, 5, 6, 7, 8]
    assert res[7]["ok"] is False and "no stream" in res[7]["message"] and "preview" not in res[7]
    assert res[6]["ok"] is False and "preview" not in res[6]
    ok = [n for n in res if res[n]["ok"]]
    assert len({res[n]["fingerprint"] for n in ok}) == len(ok) == 6, "each working channel returns a different picture"
    assert all(res[n]["preview"].startswith("data:image/jpeg;base64,") for n in ok)
    assert all(res[n]["path"] == f"/cam/realmonitor?channel={n}&subtype=0" for n in res)
    assert PW not in str(res) and "N0t" not in str(res)


def test_a_refused_login_is_tried_once_and_the_remaining_channels_are_not_attempted(nvr_env):
    c = nvr_env
    rec = c.make(mode="locked")
    legacy_duplicates(rec)
    first = probe(c, rec, 1)
    assert first["status"] == "login_refused" and first["ok"] is False and "refused the login" in first["message"]
    assert rec.logins == 1
    for n in range(2, 9):
        r = probe(c, rec, n)
        assert r["status"] == "not_tested" and r["blocked"] is True and r["retry_after_s"] > 0
    assert rec.logins == 1, "no further login attempts after the first refusal"
    assert PW not in str(first)


def test_without_a_saved_or_typed_password_nothing_is_attempted(nvr_env):
    c = nvr_env
    rec = c.make()
    r = c.post("/api/nvr/probe", json={**login(rec), "channel": 1})
    assert r.status_code == 422 and "password" in r.json()["detail"]
    assert rec.logins == 0
    typed = c.post("/api/nvr/probe", json={**login(rec), "channel": 1, "password": PW})
    assert typed.status_code == 200 and typed.json()["status"] == "available"


def test_a_saved_password_of_another_recorder_is_never_reused(nvr_env):
    c = nvr_env
    rec, other = c.make(), c.make()
    legacy_duplicates(rec)
    r = c.post("/api/nvr/probe", json={**login(other), "channel": 1})
    assert r.status_code == 422 and other.logins == 0
    r = c.post("/api/nvr/probe", json={"host": "127.0.0.1", "port": rec.port, "username": "someone-else", "channel": 1})
    assert r.status_code == 422 and rec.logins == 0


# ---------------------------------------------------------------- mapping
def full_mapping(c, rec, branch):
    existing = {code: camera(c, code)["id"] for code in ("CAM-01", "CAM-02", "CAM-03", "CAM-04")}
    maps = [{"channel": i + 1, "camera_id": cid} for i, cid in enumerate(existing.values())]
    maps += [{"channel": 5 + i, "new_camera": {"code": f"CAM-0{6 + i}", "name": f"NVR channel {5 + i}", "branch_id": branch[i % len(branch)]}} for i in range(4)]
    return maps


def test_eight_channels_become_eight_separate_cameras_and_everything_else_is_untouched(nvr_env, caplog):
    c = nvr_env
    caplog.set_level(logging.DEBUG)
    rec = c.make()
    legacy_duplicates(rec)
    before = {x["code"]: x for x in c.get("/api/cameras").json()}
    for n in range(1, 9):
        assert probe(c, rec, n)["status"] == "available"
    branches = branch_ids(c)
    r = c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": full_mapping(c, rec, branches)})
    assert r.status_code == 200, r.text
    ids = sources(c)
    mapped = {code: ids[code] for code in ("CAM-01", "CAM-02", "CAM-03", "CAM-04", "CAM-06", "CAM-07", "CAM-08", "CAM-09")}
    assert [mapped[k][3] for k in mapped] == [1, 2, 3, 4, 5, 6, 7, 8], mapped
    assert len(set(mapped.values())) == 8, "no two cameras share a channel"
    after = {x["code"]: x for x in c.get("/api/cameras").json()}
    assert set(after) == set(before) | {"CAM-06", "CAM-07", "CAM-08", "CAM-09"}
    for code in before:   # ids, names, districts, confirmations and the webcam stay exactly as they were
        for k in ("id", "name", "district", "district_verified", "branch", "monitoring"):
            assert after[code][k] == before[code][k], (code, k)
    assert after["CAM-05"] == before["CAM-05"] and after["CAM-05"]["source_type"] == "webcam"
    assert [after[k]["branch"]["id"] for k in ("CAM-06", "CAM-07", "CAM-08", "CAM-09")] == [branches[i % len(branches)] for i in range(4)]
    assert all(after[k]["district"] is None for k in ("CAM-06", "CAM-07", "CAM-08", "CAM-09"))
    assert set(c.synced[-1]) == {after[k]["id"] for k in mapped if k != "CAM-01"}, "CAM-01 already showed channel 1: not rewritten, not restarted"
    # the saved login was reused, encrypted, for every camera
    with dbm.session_factory(system=True) as s:
        for cam in s.scalars(__import__("sqlalchemy").select(Camera).where(Camera.source_type == "ip")):
            assert "N0t" not in cam.source_url_enc and "127.0.0.1" not in cam.source_url_enc
            assert camerasetup._split(crypto.decrypt_text(cam.source_url_enc))[4:] == (USER, PW)
            assert camerasetup._split(crypto.decrypt_text(cam.source_url_enc))[3].endswith("&subtype=0")
        audit = " ".join(f"{a.action} {a.detail}" for a in s.scalars(__import__("sqlalchemy").select(AuditLog)))
    assert "CAM-09 created" in audit and "CAM-02 mapped to recorder channel" in audit and "CAM-01 mapped" not in audit
    everything = [r.text, c.get("/api/cameras").text, c.get("/api/audit").text if c.get("/api/audit").status_code == 200 else "", audit, caplog.text]
    assert all(PW not in t and "N0t" not in t for t in everything)


def test_nothing_is_applied_without_confirmation_or_a_fresh_test(nvr_env):
    c = nvr_env
    rec = c.make()
    legacy_duplicates(rec)
    branches = branch_ids(c)
    maps = [{"channel": 2, "camera_id": camera(c, "CAM-02")["id"]}]
    r = c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": maps})
    assert r.status_code == 409 and "Test the channels first" in r.json()["detail"]
    probe(c, rec, 2)
    assert c.post("/api/nvr/apply", json={**login(rec), "confirm": False, "mappings": maps}).status_code == 422
    assert sources(c)["CAM-02"][3] == 1, "still the old channel: nothing was applied automatically"
    assert c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": [{"channel": 3, "camera_id": maps[0]["camera_id"]}]}).status_code == 409  # channel 3 was never tested
    assert branches


def test_an_unavailable_channel_cannot_be_mapped(nvr_env):
    c = nvr_env
    rec = c.make(missing={7})
    legacy_duplicates(rec)
    probe(c, rec, 7)
    r = c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": [{"channel": 7, "camera_id": camera(c, "CAM-03")["id"]}]})
    assert r.status_code == 409 and "not tested as available" in r.json()["detail"]
    assert camera(c, "CAM-03")["source_type"] == "none"


def test_duplicate_channels_and_cameras_are_refused_and_nothing_is_half_applied(nvr_env):
    c = nvr_env
    rec = c.make()
    legacy_duplicates(rec)
    for n in (1, 2, 3):
        probe(c, rec, n)
    a, b, d = (camera(c, k)["id"] for k in ("CAM-01", "CAM-03", "CAM-04"))
    body = lambda maps: c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": maps})  # noqa: E731
    assert body([{"channel": 1, "camera_id": a}, {"channel": 1, "camera_id": b}]).status_code == 409           # one channel, two cameras
    assert body([{"channel": 1, "camera_id": a}, {"channel": 2, "camera_id": a}]).status_code == 409           # one camera, two channels
    # CAM-01 and CAM-02 still show channel 1; mapping CAM-03 to channel 1 would show the same camera again
    r = body([{"channel": 2, "camera_id": d}, {"channel": 1, "camera_id": b}])
    assert r.status_code == 409 and "already shows that recorder channel" in r.json()["detail"]
    s = sources(c)
    assert s["CAM-04"] is None and s["CAM-03"] is None, "the first (valid) mapping was not applied either"


def test_new_cameras_need_an_existing_site_a_name_and_an_unused_id(nvr_env):
    c = nvr_env
    rec = c.make()
    legacy_duplicates(rec)
    probe(c, rec, 5)
    branches = branch_ids(c)
    new = lambda **kw: c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": [{"channel": 5, "new_camera": {"code": "CAM-06", "name": "Gate", **kw}}]})  # noqa: E731
    assert new().status_code == 422                          # no site chosen: never guessed
    assert new(branch_id=987654).status_code == 422          # not an existing site
    assert new(branch_id=branches[0], code="CAM-01").status_code == 409
    assert new(branch_id=branches[0], code="bad id!").status_code == 422
    assert new(branch_id=branches[0], name="  ").status_code == 422
    assert "CAM-06" not in {x["code"] for x in c.get("/api/cameras").json()}
    assert new(branch_id=branches[-1]).status_code == 200
    assert camera(c, "CAM-06")["branch"]["id"] == branches[-1]


def test_the_browser_webcam_is_never_remapped(nvr_env):
    c = nvr_env
    rec = c.make()
    legacy_duplicates(rec)
    probe(c, rec, 5)
    r = c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": [{"channel": 5, "camera_id": camera(c, "CAM-05")["id"]}]})
    assert r.status_code == 409 and camera(c, "CAM-05")["source_type"] == "webcam"


# ---------------------------------------------------------------- the single-camera form can no longer create the original mistake
def test_saving_a_second_camera_on_an_already_used_channel_is_refused(nvr_env):
    c = nvr_env
    rec = c.make()
    put_source(f"rtsp://{USER}:x@127.0.0.1:{rec.port}/cam/realmonitor?channel=1&subtype=0", "CAM-01")
    cam3 = camera(c, "CAM-03")["id"]
    form = lambda ch, st: {"source": {"kind": "nvr", "vendor": "dahua", "host": "127.0.0.1", "port": rec.port, "channel": ch, "stream": st, "username": USER, "password": "x"}}  # noqa: E731
    r = c.put(f"/api/cameras/{cam3}", json=form(1, "sub"))      # the sub stream of the same channel is the same camera
    assert r.status_code == 409 and "CAM-01" in r.json()["detail"]
    assert c.put(f"/api/cameras/{cam3}", json=form(3, "main")).status_code == 200
    legacy = camera(c, "CAM-01")["id"]
    assert c.put(f"/api/cameras/{legacy}", json=form(1, "main")).status_code == 200, "re-saving a camera on its own channel is not a conflict"


def test_only_administrators_can_discover_or_apply(nvr_env):
    from fastapi.testclient import TestClient
    from app.main import app
    rec = nvr_env.make()
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    h = {"x-csrf-token": rev.get("/api/auth/me").json().get("csrf_token", "")}
    assert rev.post("/api/nvr/probe", json={**login(rec), "channel": 1, "password": PW}, headers=h).status_code == 403
    assert rev.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": [{"channel": 1, "camera_id": 1}]}, headers=h).status_code == 403
    assert TestClient(app).post("/api/nvr/probe", json={**login(rec), "channel": 1}).status_code in (401, 403)
    assert rec.logins == 0


def test_a_channel_the_recorder_does_not_answer_is_reported_and_the_other_channels_are_still_tested(nvr_env):
    c = nvr_env
    rec = c.make(silent={2})
    legacy_duplicates(rec)
    res = {n: probe(c, rec, n) for n in (1, 2, 3)}
    assert res[1]["status"] == "available" and res[3]["status"] == "available"
    assert res[2]["status"] == "no_answer" and res[2]["ok"] is False and "did not answer" in res[2]["message"]
    assert "status None" not in res[2]["message"]
    assert not nvr._blocked, "a silent channel is not a refused login: nothing is blocked"


def test_rediscovering_and_applying_the_same_mapping_again_changes_no_camera_number_channel_or_setting(nvr_env):
    """Numbers and channels are separate and stable: a second run over an already mapped recorder keeps every camera ID, its channel and its settings."""
    c = nvr_env
    rec = c.make()
    legacy_duplicates(rec)
    for n in range(1, 9):
        probe(c, rec, n)
    branches = branch_ids(c)
    maps = full_mapping(c, rec, branches)
    assert c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": maps}).status_code == 200
    first = {x["code"]: (x["id"], x["name"], x["branch"]["id"]) for x in c.get("/api/cameras").json()}
    src_first = sources(c)
    for n in range(1, 9):
        probe(c, rec, n)  # rediscovery
    synced_before = len(c.synced)
    assert c.post("/api/nvr/apply", json={**login(rec), "confirm": True, "mappings": maps[:4]}).status_code == 200
    second = {x["code"]: (x["id"], x["name"], x["branch"]["id"]) for x in c.get("/api/cameras").json()}
    assert second == first, "no camera was added, renumbered, renamed or moved"
    assert sources(c) == src_first, "every camera still shows the same recorder channel"
    assert c.synced[synced_before:] in ([], [()]) or all(not ids for ids in c.synced[synced_before:]), "nothing was restarted"
    assert sorted(first) == ["CAM-01", "CAM-02", "CAM-03", "CAM-04", "CAM-05", "CAM-06", "CAM-07", "CAM-08", "CAM-09"], "no number is duplicated or skipped"
