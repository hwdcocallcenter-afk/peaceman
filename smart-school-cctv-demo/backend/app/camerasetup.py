"""Connecting a real camera: build the stream address from its parts, test a source without saving it, and describe a saved
source WITHOUT its secrets.

The stream address (which may contain a user name and password) is stored encrypted in Camera.source_url_enc and never sent to
a browser, written to a log or put in an audit entry. Nothing here invents an address, port, user name or password: every value
comes from the administrator, and the vendor path formats below are only suggestions the administrator chooses.
"""
import base64
import hashlib
import logging
import os
import re
import socket
import threading
import time
from typing import Literal, Optional
from urllib.parse import quote, unquote, urlsplit

import cv2
from pydantic import BaseModel, Field, SecretStr

from . import live
from .config import settings

log = logging.getLogger("camerasetup")

# Common default stream paths of two widespread recorder families. A suggestion only: the manual of the recorder is the authority.
NVR_VENDORS = {
    "hikvision": ("Hikvision (channel 1 main = 101)", "/Streaming/Channels/{n}0{s}", {"main": 1, "sub": 2}),
    "dahua": ("Dahua / Amcrest (realmonitor)", "/cam/realmonitor?channel={n}&subtype={s}", {"main": 0, "sub": 1}),
}
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
URL_CREDS_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")
SCHEMES = ("rtsp", "rtsps", "http", "https")


class SourceIn(BaseModel):
    kind: Literal["local_device", "ip", "nvr", "video_file", "simulated", "webcam", "none"]
    device_index: Optional[int] = Field(None, ge=0, le=live.MAX_DEVICE_INDEX)
    url: Optional[str] = Field(None, max_length=500)  # a complete address typed by the administrator (advanced)
    protocol: Literal["rtsp", "rtsps", "http", "https"] = "rtsp"
    host: Optional[str] = Field(None, max_length=253)
    port: Optional[int] = Field(None, ge=1, le=65535)
    path: Optional[str] = Field(None, max_length=300)
    username: Optional[str] = Field(None, max_length=100)
    password: Optional[SecretStr] = None  # SecretStr: never printed in a log line or an error
    vendor: Optional[Literal["hikvision", "dahua", "custom"]] = None
    channel: int = Field(1, ge=1, le=256)
    stream: Literal["main", "sub"] = "main"
    video_file: Optional[str] = Field(None, max_length=200)


class SetupError(ValueError):
    pass


def scrub(text: str, *secrets: str) -> str:
    """Remove credentials from any message before it is shown or logged."""
    out = URL_CREDS_RE.sub(r"\1***@", str(text))
    for s in secrets:
        if s:
            out = out.replace(s, "***").replace(quote(s, safe=""), "***")
    return out


def _clean_path(path: str) -> str:
    path = (path or "").strip()
    if any(ord(ch) < 32 or ch in " \\" for ch in path):
        raise SetupError("The stream path must not contain spaces, backslashes or control characters.")
    return path if path.startswith("/") or not path else "/" + path


def _check_host(host: str) -> str:
    host = (host or "").strip()
    if not host:
        raise SetupError("Enter the camera or recorder address (an IP address such as the one on its label, or its network name).")
    if not HOST_RE.match(host):
        raise SetupError("The address may contain only letters, digits, dots and hyphens (no rtsp://, no user name, no port, no path).")
    return host


def _parse(url: str):
    sp = urlsplit(url)
    return sp.scheme.lower(), sp.hostname or "", sp.port, unquote(sp.username or ""), unquote(sp.password or ""), (sp.path or "") + (f"?{sp.query}" if sp.query else "")


def resolve(src: SourceIn, existing: Optional[str] = None) -> tuple[str, Optional[str]]:
    """Turn the form into (camera source_type, stored value). `existing` is the camera's saved address: a blank password on an
    unchanged host/user keeps the saved password, so editing a camera does not mean typing the password again."""
    kind = src.kind
    if kind in ("simulated", "webcam", "none"):
        return kind, None
    if kind == "local_device":
        if src.device_index is None:
            raise SetupError("Choose the USB camera (use Detect cameras on this computer).")
        return "local_device", str(src.device_index)
    if kind == "video_file":
        name = (src.video_file or "").strip()
        if not name or not live.resolve_media(name):
            raise SetupError("Video file not found in backend/demo_media.")
        return "video_file", name
    # network camera or recorder
    pw = src.password.get_secret_value() if src.password else ""
    user = (src.username or "").strip()
    if src.url and src.url.strip():
        url = src.url.strip()
        scheme, host, _port, u, p, _path = _parse(url)
        if scheme not in SCHEMES or not host:
            raise SetupError("The address must start with rtsp://, rtsps://, http:// or https:// and include a host.")
        if any(ch in url for ch in " \r\n\t"):
            raise SetupError("The address must not contain spaces.")
        return "ip", url
    host = _check_host(src.host or "")
    port = src.port
    if kind == "nvr":
        v = src.vendor or "custom"
        if v in NVR_VENDORS:
            _label, fmt, streams = NVR_VENDORS[v]
            path = fmt.format(n=src.channel, s=streams[src.stream])
        else:
            if not (src.path or "").strip():
                raise SetupError("Enter the stream path for this recorder (see its manual), or choose a recorder family.")
            path = _clean_path(src.path or "")
    else:
        path = _clean_path(src.path or "")
    if existing and not pw and user:
        _s, eh, ep, eu, epw, _p = _parse(existing)
        if eh.lower() == host.lower() and (ep or None) == (port or None) and eu == user:
            pw = epw
    auth = ""
    if user or pw:
        auth = quote(user, safe="") + (f":{quote(pw, safe='')}" if pw else "") + "@"
    return "ip", f"{src.protocol}://{auth}{host}{':' + str(port) if port else ''}{path}"


def stream_identity(url: Optional[str]) -> Optional[tuple]:
    """Which physical stream an RTSP address points at: (host, port, family, channel). The main and sub stream of one recorder channel are the
    same camera, so they share an identity. None for anything that is not an RTSP address."""
    if not url:
        return None
    scheme, host, port, path, _u, _p = _split(url)
    if scheme not in ("rtsp", "rtsps") or not host:
        return None
    m = re.fullmatch(r"/cam/realmonitor\?channel=(\d+)&subtype=\d+", path)
    if m:
        return (host.lower(), port, "dahua", int(m.group(1)))
    m = re.fullmatch(r"/Streaming/Channels/(\d+?)0[1-9]", path)
    if m:
        return (host.lower(), port, "hikvision", int(m.group(1)))
    return (host.lower(), port, "path", path)


def describe(kind: str, stored: Optional[str]) -> dict:
    """What the edit form may show: everything except the password (which only reports whether one is saved)."""
    if kind == "local_device":
        return {"kind": "local_device", "device_index": int(stored) if stored and stored.isdigit() else None}
    if kind == "video_file":
        return {"kind": "video_file", "video_file": stored}
    if kind != "ip" or not stored:
        return {"kind": kind}
    scheme, host, port, user, pw, path = _parse(stored)
    out = {"kind": "ip", "protocol": scheme, "host": host, "port": port, "path": path, "username": user, "has_password": bool(pw),
           "vendor": None, "channel": 1, "stream": "main"}
    m = re.fullmatch(r"/Streaming/Channels/(\d+?)0([12])", path)
    if m:
        out.update(kind="nvr", vendor="hikvision", channel=int(m.group(1)), stream="main" if m.group(2) == "1" else "sub")
    m = re.fullmatch(r"/cam/realmonitor\?channel=(\d+)&subtype=([01])", path)
    if m:
        out.update(kind="nvr", vendor="dahua", channel=int(m.group(1)), stream="main" if m.group(2) == "0" else "sub")
    return out


def public_host(kind: str, stored: Optional[str]) -> Optional[str]:
    if not stored:
        return None
    if kind == "local_device":
        return f"USB device {stored}"
    if kind == "video_file":
        return stored
    _s, host, port, *_ = _parse(stored)
    return f"{host}:{port}" if port else host


# ---------------------------------------------------------------- connection test
_SLOTS = threading.BoundedSemaphore(2)  # at most two tests at once, so repeated clicks cannot pile up threads


# A connection request lost on a busy Wi-Fi link is resent by the operating system after about 1 s and 3 s; when two in a row are lost the
# connection takes about 7 s. So each attempt waits 4 s, and an attempt that got no answer at all is made once more with a fresh connection
# (which restarts the resend schedule). A refusal or an unknown address is final at once: retrying cannot change it.
CONNECT_TRY_S = 4.0
CONNECT_TRIES = 2


def _connect(host: str, port: int, per_try: float = CONNECT_TRY_S, tries: int = CONNECT_TRIES) -> socket.socket:
    """Open a TCP connection, trying once more only when nothing answered."""
    last: Optional[BaseException] = None
    for _ in range(max(1, tries)):
        try:
            return socket.create_connection((host, port), timeout=per_try)
        except (socket.timeout, TimeoutError) as e:
            last = e
    raise last  # type: ignore[misc]


def _tcp(host: str, port: int, per_try: float = CONNECT_TRY_S, tries: int = CONNECT_TRIES) -> Optional[str]:
    """None when the port answers, otherwise what is wrong, in words an administrator can act on."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return f"The address {host} could not be found. Check the IP address or name, and that this computer is on the same network as the camera."
    last = None
    for family, stype, proto, _c, addr in infos[:2]:
        for _ in range(max(1, tries)):
            try:
                with socket.socket(family, stype, proto) as s:
                    s.settimeout(per_try)
                    s.connect(addr)
                return None
            except ConnectionRefusedError:
                last = f"{host} answered but refused the connection on port {port}. The port is wrong, or the camera's RTSP/network video service is switched off."
                break  # final: trying again cannot change a refusal
            except (socket.timeout, TimeoutError):
                last = (f"No answer from {host} on port {port} in {tries} attempts ({per_try * tries:g} seconds). The address may be wrong, the camera may be off, "
                        "a firewall/network setting may be blocking it, or the network is losing packets (a weak Wi-Fi link): try again, or use a cable.")
            except OSError as e:
                last = f"{host} could not be reached on port {port} ({type(e).__name__}). Check the network connection and the address."
                break
    return last


# ---------------------------------------------------------------- RTSP handshake: which stage fails
PORT_HINTS = {
    37777: "Port 37777 is the control port of Dahua-family recorders and cameras, not an RTSP port; RTSP is usually on 554.",
    37778: "Port 37778 belongs to Dahua-family devices' own protocol, not RTSP; RTSP is usually on 554.",
    8000: "Port 8000 is the control (SDK) port of Hikvision-family devices, not an RTSP port; RTSP is usually on 554.",
    80: "Port 80 is normally the device's web page, not RTSP; RTSP is usually on 554.",
    8080: "Port 8080 is normally the device's web page, not RTSP; RTSP is usually on 554.",
    443: "Port 443 is normally the device's secure web page, not RTSP; RTSP is usually on 554.",
}
HIK_PATH = re.compile(r"^/Streaming/Channels/\d+", re.I)


def port_hint(port: int) -> str:
    return PORT_HINTS.get(port, "")


def path_hint(path: str, dahua_like: bool) -> str:
    """Only a suggestion: the saved address is never rewritten."""
    if HIK_PATH.match(path):
        return ("That path is Hikvision's format" + (", but this device identifies itself like a Dahua-family device. " if dahua_like else ". ") +
                "Dahua / Amcrest devices use /cam/realmonitor?channel=<n>&subtype=<0 main, 1 sub>: choose the recorder family 'Dahua / Amcrest' in the form.")
    if path.startswith("/cam/realmonitor"):
        return "That path is the Dahua / Amcrest format. Hikvision devices use /Streaming/Channels/<channel><01 main or 02 sub> (channel 3 sub stream = 302)."
    return "Check the stream path in the camera's or recorder's manual (the form can build it for Hikvision and Dahua families)."


def _read_rtsp(s, wait: float):
    s.settimeout(wait)
    buf = b""
    try:
        while b"\r\n\r\n" not in buf:
            d = s.recv(65536)
            if not d:
                break
            buf += d
    except (socket.timeout, TimeoutError, OSError):
        pass
    head, _, rest = buf.partition(b"\r\n\r\n")
    m = re.search(rb"content-length:\s*(\d+)", head, re.I)
    body = rest
    try:
        while m and len(body) < int(m.group(1)):
            d = s.recv(65536)
            if not d:
                break
            body += d
    except (socket.timeout, TimeoutError, OSError):
        pass
    return head.decode("latin1", "replace"), body.decode("latin1", "replace")


def _status(head: str) -> Optional[int]:
    m = re.match(r"RTSP/\d\.\d\s+(\d{3})", head)
    return int(m.group(1)) if m else None


def _auth_header(head: str, method: str, uri: str, user: str, pw: str) -> Optional[str]:
    chal = [l.split(":", 1)[1].strip() for l in head.split("\r\n") if l.lower().startswith("www-authenticate:")]
    for c in chal:
        if c.lower().startswith("digest "):
            f = dict(re.findall(r'(\w+)="?([^",]*)"?', c[7:]))
            ha1 = hashlib.md5(f"{user}:{f.get('realm', '')}:{pw}".encode()).hexdigest()
            ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
            if "auth" in f.get("qop", ""):
                nc, cn = "00000001", hashlib.md5(os.urandom(8)).hexdigest()[:16]
                resp = hashlib.md5(f"{ha1}:{f.get('nonce', '')}:{nc}:{cn}:auth:{ha2}".encode()).hexdigest()
                tail = f', qop=auth, nc={nc}, cnonce="{cn}"'
            else:
                resp, tail = hashlib.md5(f"{ha1}:{f.get('nonce', '')}:{ha2}".encode()).hexdigest(), ""
            return f'Digest username="{user}", realm="{f.get("realm", "")}", nonce="{f.get("nonce", "")}", uri="{uri}", response="{resp}"{tail}'
    for c in chal:
        if c.lower().startswith("basic"):
            return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
    return None


def rtsp_handshake(host: str, port: int, path: str, user: str, pw: str, timeout: float = 5.0) -> dict:
    """Talk plain RTSP to the camera before any decoder is involved, so the failing stage can be named: not an RTSP port, login refused, path not
    found, no video track. One OPTIONS and at most two DESCRIBE requests (one without and one with the login); no session is created.
    Nothing returned contains the address, user name or password."""
    base = f"rtsp://{host}:{port}"
    try:
        s = _connect(host, port)  # tolerant of a lost first packet, like the port check before it
        s.settimeout(timeout)
    except OSError:
        return {"ok": False, "stage": "network", "message": f"{host} did not accept a connection on port {port}."}
    try:
        cseq = 0

        def ask(method: str, uri: str, extra: str = "") -> tuple[str, str]:
            nonlocal cseq
            cseq += 1
            s.sendall(f"{method} {uri} RTSP/1.0\r\nCSeq: {cseq}\r\nUser-Agent: smart-cctv-test\r\n{extra}\r\n".encode())
            return _read_rtsp(s, timeout)
        head, _ = ask("OPTIONS", base + "/")
        hint = port_hint(port)
        if not head:
            return {"ok": False, "stage": "rtsp", "message": f"{host}:{port} accepts connections but does not answer RTSP, so this is not an RTSP port. {hint}".strip()}
        if _status(head) is None:
            return {"ok": False, "stage": "rtsp", "message": f"{host}:{port} answers, but not with RTSP (it looks like a web page or a vendor protocol). {hint}".strip()}
        uri = base + path
        head, body = ask("DESCRIBE", uri, "Accept: application/sdp\r\n")
        st, used_login = _status(head), False
        silent = (f"{host}:{port} accepted the connection but did not answer the stream request within {timeout:g} seconds. The recorder may be busy "
                  "or limit how many streams can be watched at once, or nothing may be connected to that channel.")
        if st is None:
            return {"ok": False, "stage": "rtsp", "message": silent}
        dahua_like = bool(re.search(r'realm="Login to ', head))
        if st == 401:
            if not user:
                return {"ok": False, "stage": "auth", "message": "The camera requires a user name and password, and none is saved."}
            ah = _auth_header(head, "DESCRIBE", uri, user, pw)
            if not ah:
                return {"ok": False, "stage": "auth", "message": "The camera asks for a sign-in method this system does not support."}
            head, body = ask("DESCRIBE", uri, f"Accept: application/sdp\r\nAuthorization: {ah}\r\n")
            st, used_login = _status(head), True
            if st is None:
                return {"ok": False, "stage": "rtsp", "message": silent}
            if st == 401:
                return {"ok": False, "stage": "auth", "message": "The camera refused the login: wrong user name or password, an account that may not watch live video, or an account locked after too many failed attempts."}
        if st in (404, 454):
            return {"ok": False, "stage": "path", "message": ("The login was accepted, but" if used_login else "The camera is reachable, but") +
                    " it has no stream at that path. " + path_hint(path, dahua_like)}
        if st == 403:
            return {"ok": False, "stage": "auth", "message": "The camera answered 'forbidden': this account may not view that channel or stream."}
        if st != 200:
            return {"ok": False, "stage": "rtsp", "message": f"The camera answered the stream request with RTSP status {st}."}
        codecs = [c.upper() for c in re.findall(r"a=rtpmap:\d+\s+([A-Za-z0-9\-]+)/", body)]
        media = re.findall(r"^m=(\w+)", body, re.M)
        if "video" not in media:
            return {"ok": False, "stage": "codec", "message": "The camera answered correctly but the stream has no video track."}
        video = [c for c in codecs if c not in ("PCMA", "PCMU", "MPEG4-GENERIC", "L16", "G726-32", "OPUS", "AAC")] or codecs
        return {"ok": True, "stage": "rtsp", "message": "RTSP answered correctly.", "codecs": video[:3]}
    except OSError:
        return {"ok": False, "stage": "rtsp", "message": f"The connection to {host}:{port} dropped while talking RTSP."}
    finally:
        s.close()


def _split(value: str):
    sp = urlsplit(value)
    path = (sp.path or "/") + (f"?{sp.query}" if sp.query else "")
    return sp.scheme.lower(), sp.hostname or "", sp.port or {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}.get(sp.scheme.lower(), 554), path, unquote(sp.username or ""), unquote(sp.password or "")


def diagnose(kind: str, value: str) -> Optional[dict]:
    """Before the decoder is started, find out what is wrong with an RTSP camera: {"ok", "stage", "message", "codecs"}. The stage is network (host or
    port not answering), rtsp (not an RTSP port), auth (login refused), path (no stream there), codec, or error. One login attempt at most. None for
    sources it does not cover (USB, files, http streams)."""
    if kind != "ip" or not value:
        return None
    try:
        scheme, host, port, path, user, pw = _split(value)
        if not host:
            return None
        problem = _tcp(host, port)
        if problem:
            return {"ok": False, "stage": "network", "message": scrub(problem, pw)}
        if scheme != "rtsp":
            return None
        r = rtsp_handshake(host, port, path, user, pw, 5.0)
        if r["ok"]:
            return {"ok": True, "stage": "rtsp", "codecs": r.get("codecs") or [],
                    "message": f"RTSP answered correctly (video: {', '.join(r.get('codecs') or ['unknown'])}) but the decoder could not open the stream."}
        return {"ok": False, "stage": r["stage"], "message": scrub(r["message"], pw)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "stage": "error", "message": f"The connection check failed ({type(e).__name__})."}


def quick_diagnosis(kind: str, value: str) -> Optional[str]:
    """The diagnosis as one sentence (None for sources it does not cover)."""
    d = diagnose(kind, value)
    return d["message"] if d else None


def rtsp_transport_state() -> dict:
    """The RTSP transport really in effect. The decoder reads OPENCV_FFMPEG_CAPTURE_OPTIONS only from the environment the server process was
    started with (setting it from inside the running server has no effect, verified), so start.ps1 sets it from CAMERA_RTSP_TRANSPORT."""
    opts = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS", "")
    active = "tcp" if "rtsp_transport;tcp" in opts else "udp" if "rtsp_transport;udp" in opts else "auto"
    wanted = settings.camera_rtsp_transport if settings.camera_rtsp_transport in ("auto", "tcp", "udp") else "auto"
    note = None
    if wanted != "auto" and active != wanted:
        note = (f"CAMERA_RTSP_TRANSPORT={wanted} is set, but the server was started without it in effect (now: {active}). Start the server with "
                f"start.ps1, or set OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;{wanted} in the window before starting it.")
    return {"wanted": wanted, "active": active, "note": note}


def _read_one(cap, timeout: float):
    end = time.time() + timeout
    while time.time() < end:
        ok, frame = cap.read()
        if ok and frame is not None:
            return frame
        time.sleep(0.05)
    return None


def _probe(kind: str, value: str, timeout: float, secrets: tuple) -> dict:
    t0 = time.time()
    cap = None
    codec_txt = ""
    try:
        if kind == "local_device":
            cap = live.open_device(int(value))
            if not cap.isOpened():
                return {"ok": False, "stage": "open", "message": f"USB camera {value} could not be opened. It may be unplugged, used by another program (close other apps that use the camera), or not supported."}
        elif kind == "video_file":
            p = live.resolve_media(value)
            cap = cv2.VideoCapture(str(p)) if p else None
            if cap is None or not cap.isOpened():
                return {"ok": False, "stage": "open", "message": "The video file could not be opened."}
        else:
            scheme, host, port, path, user, pw = _split(value)
            problem = _tcp(host, port)
            if problem:
                return {"ok": False, "stage": "network", "message": problem + (" " + port_hint(port) if port_hint(port) and "refused" not in problem else "")}
            if scheme == "rtsp":  # name the failing stage before any decoder is involved
                hs = rtsp_handshake(host, port, path, user, pw, min(5.0, timeout))
                if not hs["ok"]:
                    return {"ok": False, "stage": hs["stage"], "message": scrub(hs["message"], pw)}
                codec_txt = f" (video: {', '.join(hs.get('codecs') or [])})" if hs.get("codecs") else ""
            cap = live.open_stream(value)
            if not cap.isOpened():
                return {"ok": False, "stage": "stream", "message": f"The camera answered RTSP correctly{codec_txt} but the decoder could not open the stream. "
                                                                  "If the video format is H.265 or unusual, set the camera's stream to H.264. Check that RTSP is enabled and that the recorder allows another viewer."}
        frame = _read_one(cap, timeout)
        if frame is None:
            return {"ok": False, "stage": "frame", "message": f"The stream opened{codec_txt} but no picture arrived within {timeout:g} seconds. The camera may be busy, the channel may have no signal, "
                                                              f"the picture format may not be supported, or the network may be dropping the video packets (RTSP transport in use: {rtsp_transport_state()['active']})."}
        h, w = frame.shape[:2]
        return {"ok": True, "stage": "frame", "width": w, "height": h, "seconds": round(time.time() - t0, 1),
                "message": f"A live picture was received ({w}x{h}) in {time.time() - t0:.1f} seconds{codec_txt}."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "stage": "error", "message": scrub(f"The test failed ({type(e).__name__}).", *secrets)}
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:  # noqa: BLE001
                pass


def test_source(kind: str, value: Optional[str], secrets: tuple = ()) -> dict:
    """Open the source, receive one picture, close it. Saves nothing. The whole test is bounded: a hung open is abandoned (its thread is a daemon)."""
    if kind in ("simulated", "webcam", "none"):
        return {"ok": True, "stage": "none", "message": {"simulated": "Simulated footage is generated here; there is no camera to test.",
                                                        "webcam": "A browser webcam is tested in the browser when it is started on the camera card.",
                                                        "none": "No source selected; nothing to test."}[kind], "checked": False}
    if not _SLOTS.acquire(blocking=False):
        return {"ok": False, "stage": "busy", "message": "Two connection tests are already running. Wait a moment and try again."}
    timeout = float(settings.camera_test_timeout_s)
    box: dict = {}

    def run():
        try:
            box["r"] = _probe(kind, value or "", timeout, secrets)
        finally:
            _SLOTS.release()
    th = threading.Thread(target=run, daemon=True, name="camera-test")
    th.start()
    budget = timeout + 2 * CONNECT_TRY_S * CONNECT_TRIES + 4  # the picture wait, two tolerant connections, and some slack
    th.join(budget)
    if th.is_alive():
        return {"ok": False, "stage": "timeout", "message": f"The test did not finish within {budget:g} seconds and was abandoned. The camera is not responding."}
    out = {**box.get("r", {"ok": False, "stage": "error", "message": "The test failed."}), "checked": True}
    if kind == "ip" and (value or "").lower().startswith("rtsp"):
        ts = rtsp_transport_state()
        out["transport"] = ts["active"]
        if ts["note"]:
            out["message"] = out["message"] + " " + ts["note"]
    return out
