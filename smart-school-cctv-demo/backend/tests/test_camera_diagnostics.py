"""IP camera connection diagnosis: which stage fails (not RTSP, login refused, path not found, codec, no frames), hints for common mix-ups,
the reason the worker reports, and the RTSP transport option (auto / tcp / udp).

SIMULATED: a small fake RTSP server on 127.0.0.1 (the real OpenCV/FFmpeg client talks to it). It has no video, so a full "live picture" through
RTSP is NOT covered here; the same stages were checked once against a real Dahua-family recorder by hand (see the investigation notes).
"""
import hashlib
import os
import re
import socket
import subprocess
import sys
import threading
import time

import pytest

from app import camerasetup, health, live
from app.config import settings

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PW = "p@ss/w0rd#1"
SDP_H265 = "v=0\r\ns=t\r\nt=0 0\r\nm=video 0 RTP/AVP 98\r\na=rtpmap:98 H265/90000\r\na=control:trackID=0\r\nm=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=control:trackID=1\r\n"
SDP_AUDIO = "v=0\r\ns=t\r\nt=0 0\r\nm=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=control:trackID=0\r\n"


class FakeRtsp:
    """mode: 'rtsp' (speaks RTSP), 'silent' (accepts, never answers), 'http' (answers with something that is not RTSP)."""

    def __init__(self, mode="rtsp", login=None, realm="Login to abc123", paths=("/ok",), sdp=SDP_H265):
        self.mode, self.login, self.realm, self.paths, self.sdp = mode, login, realm, set(paths), sdp
        self.describes, self.setups, self.transports = 0, 0, []
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.alive = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.alive:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c):
        c.settimeout(10)
        buf = b""
        try:
            if self.mode == "silent":
                time.sleep(10)
                return
            while True:
                while b"\r\n\r\n" not in buf:
                    d = c.recv(4096)
                    if not d:
                        return
                    buf += d
                head, buf = buf.split(b"\r\n\r\n", 1)
                lines = head.decode("latin1").split("\r\n")
                if self.mode == "http":
                    c.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                    return
                method, uri, _ = lines[0].split(" ", 2)
                hdr = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
                cseq = hdr.get("cseq", "1")
                path = "/" + uri.split("/", 3)[3] if uri.count("/") >= 3 else "/"
                if method == "OPTIONS":
                    c.sendall(f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nPublic: OPTIONS, DESCRIBE, SETUP, PLAY\r\n\r\n".encode())
                elif method == "DESCRIBE":
                    self.describes += 1
                    if self.login and not self._authed(method, hdr.get("authorization", "")):
                        c.sendall(f'RTSP/1.0 401 Unauthorized\r\nCSeq: {cseq}\r\nWWW-Authenticate: Digest realm="{self.realm}", nonce="0123456789abcdef"\r\n\r\n'.encode())
                    elif path not in self.paths:
                        c.sendall(f"RTSP/1.0 404 Not Found\r\nCSeq: {cseq}\r\n\r\n".encode())
                    else:
                        c.sendall((f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\nContent-Type: application/sdp\r\nContent-Length: {len(self.sdp)}\r\nContent-Base: {uri}/\r\n\r\n" + self.sdp).encode())
                elif method == "SETUP":
                    self.setups += 1
                    self.transports.append(hdr.get("transport", ""))
                    c.sendall(f"RTSP/1.0 461 Unsupported Transport\r\nCSeq: {cseq}\r\n\r\n".encode())  # the probe ends here: there is no video behind it
        except OSError:
            pass
        finally:
            c.close()

    def _authed(self, method, auth):
        if not auth.lower().startswith("digest "):
            return False
        f = dict(re.findall(r'(\w+)="?([^",]*)"?', auth[7:]))
        user, pw = self.login
        ha1 = hashlib.md5(f"{user}:{self.realm}:{pw}".encode()).hexdigest()
        ha2 = hashlib.md5(f"{method}:{f.get('uri')}".encode()).hexdigest()
        return f.get("username") == user and f.get("response") == hashlib.md5(f"{ha1}:{f.get('nonce')}:{ha2}".encode()).hexdigest()

    def url(self, path="/ok", user="admin", pw=PW):
        from urllib.parse import quote
        auth = f"{quote(user, safe='')}:{quote(pw, safe='')}@" if user else ""
        return f"rtsp://{auth}127.0.0.1:{self.port}{path}"

    def stop(self):
        self.alive = False
        self.srv.close()


@pytest.fixture
def fake(monkeypatch):
    made = []
    monkeypatch.setattr(settings, "camera_test_timeout_s", 4)
    monkeypatch.setattr(settings, "live_read_timeout_s", 4)

    def make(**kw):
        f = FakeRtsp(**kw)
        made.append(f)
        return f
    yield make
    for f in made:
        f.stop()


def probe(url, secret=PW):
    return camerasetup.test_source("ip", url, (secret,))


# ---------------------------------------------------------------- stage by stage
def test_a_port_that_accepts_connections_but_is_not_rtsp_is_named_not_left_to_time_out(fake, monkeypatch):
    f = fake(mode="silent")
    t0 = time.time()
    r = probe(f.url())
    assert r["ok"] is False and r["stage"] == "rtsp" and "not an RTSP port" in r["message"] and time.time() - t0 < 12
    monkeypatch.setitem(camerasetup.PORT_HINTS, f.port, "Port hint for the test.")  # the same case on a known vendor port gets its hint
    assert "Port hint for the test." in probe(f.url())["message"]


def test_a_port_that_answers_with_something_other_than_rtsp_is_named(fake):
    r = probe(fake(mode="http").url())
    assert r["ok"] is False and r["stage"] == "rtsp" and "not with RTSP" in r["message"]


def test_a_refused_login_is_named_and_the_decoder_is_not_tried_with_the_same_wrong_password(fake):
    f = fake(login=("admin", PW))
    r = probe(f.url(pw="wrong-password"), "wrong-password")
    assert r["ok"] is False and r["stage"] == "auth" and "refused the login" in r["message"]
    assert "wrong-password" not in str(r) and f.describes == 2 and f.setups == 0  # one DESCRIBE without and one with the login: nothing more is sent to the camera


def test_a_camera_that_wants_a_login_when_none_is_saved_says_so(fake):
    r = probe(fake(login=("admin", PW)).url(user=""))
    assert r["ok"] is False and r["stage"] == "auth" and "none is saved" in r["message"]


def test_a_hikvision_style_path_on_a_dahua_style_device_gets_the_dahua_hint_without_rewriting_anything(fake):
    f = fake(login=("admin", PW), realm="Login to 99331fdf", paths=("/cam/realmonitor?channel=8&subtype=1",))
    url = f.url("/Streaming/Channels/801")
    r = probe(url)
    assert r["ok"] is False and r["stage"] == "path" and "login was accepted" in r["message"]
    assert "Dahua-family" in r["message"] and "/cam/realmonitor?channel=<n>&subtype=<0 main, 1 sub>" in r["message"]
    assert PW not in str(r)


def test_a_dahua_style_path_on_a_hikvision_style_device_gets_the_hikvision_hint(fake):
    f = fake(login=("admin", PW), realm="hikvision", paths=("/Streaming/Channels/101",))
    r = probe(f.url("/cam/realmonitor?channel=1&subtype=0"))
    assert r["stage"] == "path" and "/Streaming/Channels/<channel><01 main or 02 sub>" in r["message"]


def test_a_stream_without_a_video_track_is_named(fake):
    r = probe(fake(paths=("/ok",), sdp=SDP_AUDIO).url(user=""))
    assert r["ok"] is False and r["stage"] == "codec" and "no video track" in r["message"]


def test_when_rtsp_answers_correctly_but_the_decoder_cannot_open_it_the_codec_is_reported(fake):
    f = fake(login=("admin", PW))
    r = probe(f.url())
    assert r["ok"] is False and r["stage"] == "stream" and "H265" in r["message"] and "decoder" in r["message"] and "H.264" in r["message"]
    assert f.setups >= 1  # the decoder really tried


def test_refused_and_unreachable_ports_keep_their_clear_messages_and_vendor_ports_get_a_hint(monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    r = probe(f"rtsp://127.0.0.1:{port}/x", "")
    assert r["stage"] == "network" and "refused" in r["message"]
    assert "Dahua-family" in camerasetup.port_hint(37777) and "Hikvision" in camerasetup.port_hint(8000) and "web page" in camerasetup.port_hint(80)
    assert camerasetup.port_hint(554) == "" and camerasetup.port_hint(12345) == ""


def test_http_streams_are_unchanged_by_the_handshake(live_client_free_port=None):
    # no RTSP handshake is attempted for http:// sources (their tests live in test_camera_setup)
    r = camerasetup.test_source("ip", "http://127.0.0.1:1/x", ())
    assert r["stage"] == "network"


# ---------------------------------------------------------------- the one-sentence reason the worker reports
def test_quick_diagnosis_gives_the_failing_stage_in_a_sentence(fake):
    assert "not an RTSP port" in camerasetup.quick_diagnosis("ip", fake(mode="silent").url())
    assert "refused the login" in camerasetup.quick_diagnosis("ip", fake(login=("admin", PW)).url(pw="nope"))
    assert "no stream at that path" in camerasetup.quick_diagnosis("ip", fake(login=("admin", PW), paths=("/other",)).url("/ok"))
    ok = camerasetup.quick_diagnosis("ip", fake().url(user=""))
    assert "RTSP answered correctly" in ok and "H265" in ok and "decoder" in ok
    assert camerasetup.quick_diagnosis("local_device", "0") is None and camerasetup.quick_diagnosis("ip", "") is None
    assert PW not in str([camerasetup.quick_diagnosis("ip", fake(login=("admin", PW)).url(pw="nope"))])


def test_the_worker_reports_the_stage_and_retries_with_growing_delays_not_in_a_storm(client, monkeypatch):
    calls = []
    monkeypatch.setattr(camerasetup, "diagnose", lambda kind, value: calls.append(value) or {"ok": False, "stage": "network", "message": "Port 37777 is not an RTSP port (test)."})
    monkeypatch.setattr(health, "RETRY_EVERY_S", 0.02)
    monkeypatch.setattr(settings, "live_retry_max_s", 0.3)
    w = live.Worker(9701, "ip", "rtsp://user:secret@127.0.0.1:9/x")
    w._open = lambda: None  # never reached: the diagnosis stops the attempt first
    w.start()
    time.sleep(2.0)
    w.stop_evt.set()
    w.join(timeout=5)
    assert health.get_tracker(9701, "server").last_error == "Port 37777 is not an RTSP port (test)."
    delays = list(w.retry_history)
    assert delays[0] < delays[2] < delays[4] and max(delays) <= 0.3 + 1e-9 and all(d > 0 for d in delays)  # doubling, capped
    assert len(calls) <= 12, f"{len(calls)} attempts in 2 s: a fixed 0.02 s retry would have made about 100"
    assert "secret" not in str(w.retry) and "secret" not in str(list(w.retry_history))
    plain = live.Worker(9702, "local_device", "0")
    assert plain._open_failure_reason().startswith("USB camera device 0")  # other source types keep their own messages


# ---------------------------------------------------------------- RTSP transport
# Verified on this platform: the decoder honours OPENCV_FFMPEG_CAPTURE_OPTIONS only when the process STARTS with it (setting it from inside the
# running server has no effect), so start.ps1 sets it from CAMERA_RTSP_TRANSPORT and the server reports what is really in effect.
ROOT = os.path.dirname(BACKEND)


def _setups(fake, start_env=None):
    f = fake()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
    env.update(start_env or {})
    subprocess.run([sys.executable, "-c", f"from app import live; live.open_stream({f.url(user='')!r})"], cwd=BACKEND, env=env, capture_output=True, timeout=90)
    time.sleep(0.3)
    return f.transports


def test_by_default_the_decoder_asks_for_tcp_first_then_udp(fake):
    auto = _setups(fake)
    assert len(auto) >= 2 and "TCP" in auto[0] and "interleaved" in auto[0] and any("UDP" in t for t in auto[1:]), auto


@pytest.mark.parametrize("mode, want", [("tcp", "RTP/AVP/TCP;unicast;interleaved"), ("udp", "RTP/AVP/UDP;unicast;client_port")])
def test_a_transport_set_when_the_server_starts_is_the_only_one_used(fake, mode, want):
    got = _setups(fake, {"OPENCV_FFMPEG_CAPTURE_OPTIONS": f"rtsp_transport;{mode}"})
    assert len(got) == 1 and got[0].startswith(want), got


@pytest.mark.skipif(sys.platform != "win32", reason="start.ps1 is the Windows launcher")
@pytest.mark.parametrize("value, expected", [("tcp", "rtsp_transport;tcp"), ("udp", "rtsp_transport;udp"), ("auto", ""), ("", "")])
def test_start_ps1_turns_the_setting_into_the_decoder_option_before_the_server_starts(tmp_path, value, expected):
    envfile = tmp_path / ".env"
    envfile.write_text("PROCESS_FPS=4" + chr(10) + (f"CAMERA_RTSP_TRANSPORT={value}" + chr(10) if value else ""))
    env = dict(os.environ)
    env.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
    env.pop("CAMERA_RTSP_TRANSPORT", None)
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(ROOT, "start.ps1"), "-CheckOnly", "-EnvFile", str(envfile)],
                         env=env, capture_output=True, text=True, timeout=60).stdout
    assert f"OPENCV_FFMPEG_CAPTURE_OPTIONS={expected}" in out, out


def test_the_server_says_when_the_requested_transport_is_not_in_effect(monkeypatch):
    monkeypatch.delenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", raising=False)
    monkeypatch.setattr(settings, "camera_rtsp_transport", "tcp")
    s = camerasetup.rtsp_transport_state()
    assert s["active"] == "auto" and s["wanted"] == "tcp" and "start.ps1" in s["note"]
    monkeypatch.setenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
    assert camerasetup.rtsp_transport_state() == {"wanted": "tcp", "active": "tcp", "note": None}
    monkeypatch.setattr(settings, "camera_rtsp_transport", "bogus")
    monkeypatch.delenv("OPENCV_FFMPEG_CAPTURE_OPTIONS")
    assert camerasetup.rtsp_transport_state()["note"] is None


def test_the_connection_test_reports_the_transport_and_the_warning(fake, monkeypatch):
    monkeypatch.delenv("OPENCV_FFMPEG_CAPTURE_OPTIONS", raising=False)
    monkeypatch.setattr(settings, "camera_rtsp_transport", "tcp")
    r = probe(fake(mode="silent").url())
    assert r["transport"] == "auto" and "start.ps1" in r["message"]


def test_a_forced_transport_does_not_break_video_files_or_http_streams(tmp_path):
    """The option is for RTSP only: a video file and an http stream must still open with it set."""
    import cv2
    import numpy as np
    path = tmp_path / "t.avi"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 5, (64, 48))
    for _ in range(5):
        w.write(np.full((48, 64, 3), 90, np.uint8))
    w.release()
    code = (f"import cv2; from app import live; cap = cv2.VideoCapture({str(path)!r}); ok, f = cap.read(); print('file', ok); "
            "c2 = live.open_stream('http://127.0.0.1:1/x'); print('http-open-returns', c2 is not None)")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", OPENCV_FFMPEG_CAPTURE_OPTIONS="rtsp_transport;tcp")
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60).stdout
    assert "file True" in out and "http-open-returns True" in out, out


# ---------------------------------------------------------------- tolerance of lost connection packets (weak Wi-Fi)
class _FlakySocket:
    """A socket whose connect() times out for the first `lose` attempts of a test, then succeeds (or is refused)."""
    calls = 0
    lose = 0
    refuse = False

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def settimeout(self, t):
        pass

    def connect(self, addr):
        type(self).calls += 1
        if type(self).refuse:
            raise ConnectionRefusedError()
        if type(self).calls <= type(self).lose:
            raise socket.timeout()


@pytest.fixture
def flaky(monkeypatch):
    _FlakySocket.calls, _FlakySocket.lose, _FlakySocket.refuse = 0, 0, False
    monkeypatch.setattr(camerasetup.socket, "socket", _FlakySocket)
    return _FlakySocket


def test_one_lost_connection_attempt_no_longer_fails_the_check(flaky):
    flaky.lose = 1  # the first request is lost, the resend on a fresh connection is answered
    assert camerasetup._tcp("127.0.0.1", 554) is None and flaky.calls == 2


def test_two_lost_attempts_in_a_row_are_reported_with_the_real_wait_and_the_wifi_hint(flaky):
    flaky.lose = 99
    msg = camerasetup._tcp("127.0.0.1", 554)
    assert flaky.calls == camerasetup.CONNECT_TRIES and "in 2 attempts (8 seconds)" in msg and "losing packets" in msg and "cable" in msg


def test_a_refusal_is_final_and_is_not_retried(flaky):
    flaky.refuse = True
    msg = camerasetup._tcp("127.0.0.1", 554)
    assert flaky.calls == 1 and "refused the connection" in msg


def test_an_unknown_address_is_final_at_once():
    assert "could not be found" in camerasetup._tcp("no-such-host.invalid", 554)


def test_the_rtsp_handshake_connection_also_retries_once(monkeypatch):
    a, b = socket.socketpair()
    seen = []

    def fake_create(addr, timeout=None):
        seen.append(timeout)
        if len(seen) == 1:
            raise socket.timeout()
        return a
    monkeypatch.setattr(camerasetup.socket, "create_connection", fake_create)
    got = camerasetup._connect("127.0.0.1", 554)
    assert got is a and seen == [camerasetup.CONNECT_TRY_S, camerasetup.CONNECT_TRY_S]
    monkeypatch.setattr(camerasetup.socket, "create_connection", lambda addr, timeout=None: (_ for _ in ()).throw(socket.timeout()))
    with pytest.raises((socket.timeout, TimeoutError)):
        camerasetup._connect("127.0.0.1", 554)
    a.close()
    b.close()


def test_the_overall_time_limit_leaves_room_for_the_tolerant_connections(monkeypatch):
    monkeypatch.setattr(settings, "camera_test_timeout_s", 12)
    hang = socket.socket()
    hang.bind(("127.0.0.1", 0))
    hang.listen(5)
    try:
        monkeypatch.setattr(camerasetup, "_probe", lambda *a, **k: (time.sleep(0.2), {"ok": True, "stage": "frame", "message": "fine"})[1])
        assert camerasetup.test_source("ip", f"rtsp://127.0.0.1:{hang.getsockname()[1]}/x", ())["ok"] is True
    finally:
        hang.close()
    assert 12 + 2 * camerasetup.CONNECT_TRY_S * camerasetup.CONNECT_TRIES + 4 == 32  # worst case: the picture wait plus two tolerant connections plus slack
