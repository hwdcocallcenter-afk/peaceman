"""Recorders (NVR): register one once (address + login), discover its channels, test each channel, then let an administrator map the channels
they reviewed to camera records. Nothing is mapped automatically, and no password is ever returned, logged or put in an audit entry.

Channel discovery asks the recorder itself, through the Dahua web API (HTTP, Digest login): how many channels it has, their titles and whether a
camera is connected to each (connected / disconnected / empty). When that API is not available the administrator gets the real error and can
still test channels by number over RTSP. Nothing here invents a channel.

Login safety: requests never retry a login, channels are tested one request at a time (the browser asks for one channel per call), a recorder is
never probed by two requests at once, and a refused login blocks further logins to that recorder + user for LOGIN_BLOCK_S seconds, so a wrong or
locked account is never hammered (recorders lock an account after a few failed logins).
"""
import hashlib
import http.client
import json
import re
import threading
import time
from typing import Literal, Optional

import cv2
from fastapi import HTTPException
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, camerasetup as cs, crypto, health, live
from .config import settings
from .db import Branch, Camera, NvrDevice, utcnow

LOGIN_BLOCK_S = 120.0          # after a refused login, no further login to that recorder + user
REVIEW_VALID_S = 30 * 60       # a mapping may only use channels that were tested this recently
PREVIEW_WIDTH = 320
MAX_CHANNEL = 256              # the largest Dahua recorders; the real count comes from the device
HTTP_TIMEOUT_S = 6.0
_lock = threading.Lock()
_busy: set = set()                      # recorders being probed right now
_blocked: dict = {}                     # (org, host, port, user) -> monotonic time until which the login is not tried again
_reviewed: dict = {}                    # (org, host, port, user) -> {"at": monotonic, "channels": {n: status}}


class NvrIn(BaseModel):
    nvr_id: Optional[int] = None        # a registered recorder: its saved address and login are used
    camera_id: Optional[int] = None     # (no registered recorder) a camera whose saved login for this recorder is reused when no password is typed
    host: Optional[str] = Field(None, max_length=253)
    port: int = Field(554, ge=1, le=65535)
    username: Optional[str] = Field(None, max_length=100)
    password: Optional[SecretStr] = None


class ProbeIn(NvrIn):
    channel: int = Field(ge=1, le=MAX_CHANNEL)


class NewCamera(BaseModel):
    code: str = Field(max_length=16)
    name: str = Field(max_length=80)
    branch_id: Optional[int] = None     # no default: the administrator chooses an existing site
    district: Optional[str] = Field(None, max_length=80)  # a configured label only; it is not confirmed (spoken alerts wait for confirmation)


class Mapping(BaseModel):
    channel: int = Field(ge=1, le=MAX_CHANNEL)
    camera_id: Optional[int] = None
    new_camera: Optional[NewCamera] = None
    stream: Literal["main", "sub"] = "main"   # main stream unless the administrator chooses otherwise


class ApplyIn(NvrIn):
    mappings: list[Mapping] = Field(min_length=1, max_length=MAX_CHANNEL)
    confirm: bool = False


class DeviceIn(BaseModel):
    name: str = Field(max_length=80)
    host: str = Field(max_length=253)
    port: int = Field(554, ge=1, le=65535)
    http_port: int = Field(80, ge=1, le=65535)
    username: str = Field(max_length=100)
    password: SecretStr


class DeviceEdit(BaseModel):
    name: Optional[str] = Field(None, max_length=80)
    host: Optional[str] = Field(None, max_length=253)
    port: Optional[int] = Field(None, ge=1, le=65535)
    http_port: Optional[int] = Field(None, ge=1, le=65535)
    username: Optional[str] = Field(None, max_length=100)
    password: Optional[SecretStr] = None   # blank keeps the saved one
    enabled: Optional[bool] = None
    scan_enabled: Optional[bool] = None    # automatic recording discovery (R-01); off until verified on the real recorder


def _key(org, host: str, port: int, user: str) -> tuple:
    return (org or 0, host.strip().lower(), port, user.strip().lower())


def _org(db: Session):
    return db.info.get("org_id")


def credentials(db: Session, body: NvrIn) -> tuple[str, int, str, str]:
    """(host, rtsp port, user, password) for this recorder. A registered recorder supplies its own; otherwise a typed password wins, else the
    saved one of a camera on the SAME recorder and user."""
    if body.nvr_id:
        d = db.get(NvrDevice, body.nvr_id)
        if d is None:
            raise HTTPException(404, "Recorder not found.")
        if not d.enabled:
            raise HTTPException(409, f"{d.name} is disconnected. Connect it first.")
        return d.host, d.port, d.username, crypto.decrypt_text(d.password_enc)
    host = cs._check_host(body.host or "")
    user = (body.username or "").strip()
    if not user:
        raise HTTPException(422, "Enter the recorder's user name.")
    if body.password and body.password.get_secret_value():
        return host, body.port, user, body.password.get_secret_value()
    cams = [db.get(Camera, body.camera_id)] if body.camera_id else list(db.scalars(select(Camera).where(Camera.source_type == "ip").order_by(Camera.id)))
    for c in cams:
        if c is None or c.source_type != "ip" or not c.source_url_enc:
            continue
        _s, h, p, _path, u, pw = cs._split(crypto.decrypt_text(c.source_url_enc))
        if h.lower() == host.lower() and p == body.port and u == user and pw:
            return host, body.port, user, pw
    raise HTTPException(422, "No saved password for this recorder and user. Type the password once.")


def identity_of(url: Optional[str]) -> Optional[tuple]:
    """Which physical stream an address points at: host, port and channel (main and sub stream of one channel are the same camera)."""
    return cs.stream_identity(url) if url else None


def _blocked_for(key) -> float:
    with _lock:
        return max(0.0, _blocked.get(key, 0) - time.monotonic())


def _block(key) -> None:
    with _lock:
        _blocked[key] = time.monotonic() + LOGIN_BLOCK_S


# ---------------------------------------------------------------- the recorder's own channel list (Dahua web API)
def http_get(host: str, port: int, path: str, user: str, pw: str, timeout: float = HTTP_TIMEOUT_S) -> tuple[int, str]:
    """GET with the device's Digest (or Basic) login: one request for the challenge, at most ONE request with the login. Never retried."""
    def once(headers: dict):
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.request("GET", path, headers={"User-Agent": "smart-cctv", "Connection": "close", **headers})
            r = conn.getresponse()
            return r.status, r.headers.get_all("WWW-Authenticate") or [], r.read(1_000_000).decode("utf-8", "replace")
        finally:
            conn.close()
    st, chal, body = once({})
    if st != 401:
        return st, body
    ah = cs._auth_header("\r\n".join(f"WWW-Authenticate: {c}" for c in chal), "GET", path, user, pw)
    if not ah:
        return 401, ""
    st, _chal, body = once({"Authorization": ah})
    return st, body


def parse_kv(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            out[k.strip()] = v.strip()
    return out


STATE_MAP = {"connected": "online", "disconnected": "offline", "unconnect": "empty", "unconnected": "empty"}


def channels_from(count_text: Optional[str], titles_text: Optional[str], states_text: Optional[str]) -> tuple[Optional[int], list[dict]]:
    """The device's answers -> (channel count, [{channel, title, state}]). state: online | offline | empty | unknown. Channels are 1-based."""
    count = None
    if count_text:
        kv = parse_kv(count_text)
        for k in ("table.MaxRemoteInputChannels", "result"):
            if kv.get(k, "").isdigit():
                count = int(kv[k])
                break
    titles: dict[int, str] = {}
    for k, v in parse_kv(titles_text or "").items():
        m = re.fullmatch(r"table\.ChannelTitle\[(\d+)\]\.Name", k)
        if m:
            titles[int(m.group(1))] = v
    states: dict[int, str] = {}
    kv = parse_kv(states_text or "")
    for k, v in kv.items():
        m = re.fullmatch(r"states\[(\d+)\]\.connectionState", k)
        if m:
            ch = kv.get(f"states[{m.group(1)}].channel", m.group(1))
            if ch.lstrip("-").isdigit() and int(ch) >= 0:
                states[int(ch)] = STATE_MAP.get(v.strip().lower(), "unknown")
    if count is None and (titles or states):
        count = max([*titles, *states]) + 1
    if not count:
        return None, []
    count = min(count, MAX_CHANNEL)
    return count, [{"channel": i + 1, "title": titles.get(i, ""), "state": states.get(i, "unknown")} for i in range(count)]


def device_channels(host: str, http_port: int, user: str, pw: str, minimal: bool = False) -> dict:
    """Ask the recorder for its channels. {"ok", "stage", "message", "device_type", "channel_count", "channels"}. stage: network | auth | api | ok.
    minimal=True only checks that the login works (Connect / Refresh status)."""
    problem = cs._tcp(host, http_port, per_try=3.0, tries=1)
    if problem:
        return {"ok": False, "stage": "network", "message": f"The recorder's web service did not answer: {problem}"}
    try:
        st, body = http_get(host, http_port, "/cgi-bin/magicBox.cgi?action=getDeviceType", user, pw)
    except OSError as e:
        return {"ok": False, "stage": "network", "message": f"The recorder's web service at {host}:{http_port} dropped the connection ({type(e).__name__})."}
    if st == 401:
        return {"ok": False, "stage": "auth", "message": "The recorder refused the login: wrong user name or password, or the account is locked after too many failed attempts. "
                                                     "No further login is tried for a while."}
    if st == 403:
        return {"ok": False, "stage": "auth", "message": "The recorder accepted the login but this account may not use its web API."}
    if st != 200:
        return {"ok": False, "stage": "api", "message": f"The recorder at {host}:{http_port} does not offer the Dahua web API (it answered HTTP {st}). "
                                                    "Check the web port, or test the channels by number instead."}
    device_type = parse_kv(body).get("type", "")
    if minimal:
        return {"ok": True, "stage": "ok", "message": "Connected: the login was accepted.", "device_type": device_type}
    texts = {}
    for name, path in (("count", "/cgi-bin/magicBox.cgi?action=getProductDefinition&name=MaxRemoteInputChannels"),
                       ("count2", "/cgi-bin/devVideoInput.cgi?action=getCollect"),
                       ("titles", "/cgi-bin/configManager.cgi?action=getConfig&name=ChannelTitle"),
                       ("states", "/cgi-bin/LogicDeviceManager.cgi?action=getCameraState&uniqueChannels[0]=-1")):
        if name == "count2" and texts.get("count"):
            continue
        try:
            st, body = http_get(host, http_port, path, user, pw)
        except OSError:
            continue
        if st == 401:  # the login was accepted a moment ago: stop rather than try again
            return {"ok": False, "stage": "auth", "message": "The recorder refused the login part-way through discovery. No further login is tried for a while."}
        if st == 200:
            texts[name] = body
    count, channels = channels_from(texts.get("count") or texts.get("count2"), texts.get("titles"), texts.get("states"))
    if not count:
        return {"ok": False, "stage": "api", "device_type": device_type,
                "message": "The login worked, but the recorder did not report its channels through its web API. Test the channels by number instead."}
    states = {c["state"] for c in channels}
    note = "" if states - {"unknown"} else " It did not report which channels have a camera connected; test each channel to find out."
    return {"ok": True, "stage": "ok", "device_type": device_type, "channel_count": count, "channels": channels,
            "message": f"The recorder reports {count} channel{'s' if count != 1 else ''}.{note}"}


# ---------------------------------------------------------------- registered recorders
def _cameras_on(db: Session, d: NvrDevice) -> dict[int, Camera]:
    """channel -> the camera that shows it (matched by the recorder's address and RTSP port)."""
    out: dict[int, Camera] = {}
    for c in db.scalars(select(Camera).where(Camera.source_type == "ip").order_by(Camera.id)):
        ident = identity_of(crypto.decrypt_text(c.source_url_enc)) if c.source_url_enc else None
        if ident and ident[0] == d.host.lower() and ident[1] == d.port and ident[2] == "dahua":
            out.setdefault(ident[3], c)
    return out


def live_status(d: NvrDevice) -> dict:
    """status (live), connection (how it was decided) and last_known (the stored value). The stored nvr_devices.status is never reported as the
    current status: see recorder_monitor.connection_state."""
    from . import recorder_monitor  # imported here: recorder_monitor reads the database lazily and must not be loaded before it
    return recorder_monitor.connection_state(d)


def device_d(db: Session, d: NvrDevice) -> dict:
    """Everything about a recorder except its password."""
    cams = _cameras_on(db, d)
    try:
        channels = json.loads(d.channels_json or "[]")
    except ValueError:
        channels = []
    for ch in channels:
        c = cams.get(ch.get("channel"))
        ch["camera"] = {"id": c.id, "code": c.code, "name": c.name} if c else None
    return {"id": d.id, "name": d.name, "vendor": d.vendor, "host": d.host, "port": d.port, "http_port": d.http_port, "username": d.username,
            "has_password": bool(d.password_enc), "enabled": d.enabled, "scan_enabled": bool(d.scan_enabled), **live_status(d), "status_message": d.status_message,
            "channel_count": d.channel_count, "channels": channels, "last_checked_at": d.last_checked_at.isoformat() + "Z" if d.last_checked_at else None,
            "cameras": {str(k): {"id": c.id, "code": c.code, "name": c.name} for k, c in sorted(cams.items())}}


def _unique(db: Session, host: str, port: int, skip_id: Optional[int] = None) -> None:
    for o in db.scalars(select(NvrDevice)):
        if o.id != skip_id and o.host.lower() == host.lower() and o.port == port:
            raise HTTPException(409, f"This recorder is already registered as {o.name}.")


def create_device(db: Session, body: DeviceIn, actor: str) -> NvrDevice:
    host = cs._check_host(body.host)
    name, user, pw = " ".join(body.name.split()), body.username.strip(), body.password.get_secret_value()
    if not name or not user or not pw:
        raise HTTPException(422, "Enter a name, the user name and the password of the recorder.")
    _unique(db, host, body.port)
    d = NvrDevice(name=name, host=host, port=body.port, http_port=body.http_port, username=user, password_enc=crypto.encrypt_text(pw))
    db.add(d)
    db.commit()
    audit.log(db, actor, "admin", f"recorder {name} added", 200, f"host={host}:{body.port} web={body.http_port} (credentials are never recorded)")
    return d


def edit_device(db: Session, d: NvrDevice, body: DeviceEdit, actor: str) -> list[int]:
    """Change a recorder. When its address or login changes, the cameras that show its channels are moved to the new address/login too (each keeps
    its channel and stream). Returns the ids of those cameras, whose workers must restart."""
    old = (d.host, d.port, d.username, crypto.decrypt_text(d.password_enc))
    if body.name is not None:
        if not " ".join(body.name.split()):
            raise HTTPException(422, "The recorder needs a name.")
        d.name = " ".join(body.name.split())
    if body.host is not None:
        d.host = cs._check_host(body.host)
    if body.port is not None:
        d.port = body.port
    if body.http_port is not None:
        d.http_port = body.http_port
    if body.username is not None:
        if not body.username.strip():
            raise HTTPException(422, "The recorder needs a user name.")
        d.username = body.username.strip()
    if body.password is not None and body.password.get_secret_value():
        d.password_enc = crypto.encrypt_text(body.password.get_secret_value())
    _unique(db, d.host, d.port, d.id)
    new = (d.host, d.port, d.username, crypto.decrypt_text(d.password_enc))
    moved: list[int] = []
    if new != old:
        for c in db.scalars(select(Camera).where(Camera.source_type == "ip")):
            if not c.source_url_enc:
                continue
            scheme, h, p, path, u, _pw = cs._split(crypto.decrypt_text(c.source_url_enc))
            if h.lower() == old[0].lower() and p == old[1] and scheme == "rtsp":
                auth = cs.quote(new[2], safe="") + ":" + cs.quote(new[3], safe="") + "@"
                c.source_url_enc = crypto.encrypt_text(f"rtsp://{auth}{new[0]}:{new[1]}{path}")
                moved.append(c.id)
        d.status, d.status_message = "unknown", "Settings changed; check the connection again."
        _forget_monitor(d.id)
    if body.enabled is not None and body.enabled != d.enabled:
        d.enabled = body.enabled
        audit.log(db, actor, "admin", f"recorder {d.name} {'connected' if d.enabled else 'disconnected'}", 200, "")
    if body.scan_enabled is not None and body.scan_enabled != bool(d.scan_enabled):
        d.scan_enabled = body.scan_enabled
        audit.log(db, actor, "admin", f"recorder {d.name} automatic recording discovery {'switched on' if d.scan_enabled else 'switched off'}", 200,
                  "metadata only; no video is copied")
    db.commit()
    if d.scan_enabled and d.enabled and (body.scan_enabled or body.enabled):
        _ask_scan(d.id)
    if new != old:
        audit.log(db, actor, "admin", f"recorder {d.name} changed", 200,
                  f"host={d.host}:{d.port} web={d.http_port}; {len(moved)} camera(s) moved to the new address/login (credentials are never recorded)")
    for cid in moved:
        health.reset(cid)
    return moved


def configure_url(d: NvrDevice) -> str:
    """The address of the recorder's own web page (where its settings are changed). Host and port only: it never carries a login, and the page asks for one."""
    host = cs._check_host(d.host)
    scheme = "https" if d.http_port in (443, 8443) else "http"
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}{'' if d.http_port == default else ':' + str(d.http_port)}/"


def _ask_scan(nvr_id: int) -> None:
    """A recorder that was switched on, re-enabled or reconnected is scanned soon (the scanner de-duplicates and paces the work)."""
    try:
        from . import recording_scan
        recording_scan.scanner.request(nvr_id)
    except Exception:  # noqa: BLE001 - never let discovery break a connection check
        pass


def _feed_monitor(nvr_id: int, r: dict) -> None:
    try:
        from . import recorder_monitor
        recorder_monitor.monitor.record_check(nvr_id, r)
    except Exception:  # noqa: BLE001 - the live status is extra information; a manual check must never fail because of it
        pass


def _forget_monitor(nvr_id: int) -> None:
    try:
        from . import recorder_monitor
        recorder_monitor.monitor.forget(nvr_id)
    except Exception:  # noqa: BLE001
        pass


def check_device(db: Session, d: NvrDevice, discover: bool) -> dict:
    """Log in once (Connect / Refresh status), or ask the recorder for its channels (Discover). Stores the result on the device."""
    if not d.enabled:
        raise HTTPException(409, f"{d.name} is disconnected. Connect it first.")
    key = _key(_org(db), d.host, d.port, d.username)
    wait = _blocked_for(key)
    if wait:
        return {"ok": False, "stage": "auth", "blocked": True, "retry_after_s": round(wait),
                "message": f"Not tried: {d.name} refused the login a moment ago. No further login is tried for {round(wait)} seconds, so the account is not locked."}
    r = device_channels(d.host, d.http_port, d.username, crypto.decrypt_text(d.password_enc), minimal=not discover)
    if r["stage"] == "auth" and "refused" in r["message"]:
        _block(key)
    was_online = d.status == "online"
    d.status = "online" if r["ok"] else {"auth": "login_refused", "network": "unreachable"}.get(r["stage"], "error")
    d.status_message = r["message"][:300]
    d.last_checked_at = utcnow()
    _feed_monitor(d.id, r)
    if r.get("channels"):
        old = {c.get("channel"): c for c in json.loads(d.channels_json or "[]")}
        for ch in r["channels"]:  # keep the last picture test of each channel
            if old.get(ch["channel"], {}).get("picture"):
                ch["picture"] = old[ch["channel"]]["picture"]
        d.channel_count = r["channel_count"]
        d.channels_json = json.dumps(r["channels"])
    db.commit()
    if r["ok"] and d.scan_enabled and (discover or not was_online):  # reconnected or re-discovered: refresh what the recorder holds
        _ask_scan(d.id)
    return r


def remember_picture(db: Session, nvr_id: int, channel: int, status: str) -> None:
    d = db.get(NvrDevice, nvr_id)
    if d is None:
        return
    chans = json.loads(d.channels_json or "[]")
    for ch in chans:
        if ch.get("channel") == channel:
            ch["picture"] = status
            break
    else:
        chans.append({"channel": channel, "title": "", "state": "unknown", "picture": status})
        chans.sort(key=lambda c: c["channel"])
    d.channels_json = json.dumps(chans)
    db.commit()


# ---------------------------------------------------------------- one channel: RTSP login, stream, one picture
def _thumb(frame) -> tuple[str, str]:
    import base64
    h, w = frame.shape[:2]
    small = cv2.resize(frame, (PREVIEW_WIDTH, max(1, round(h * PREVIEW_WIDTH / w)))) if w > PREVIEW_WIDTH else frame
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 70])
    fp = hashlib.sha1(cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (16, 16), interpolation=cv2.INTER_AREA).tobytes()).hexdigest()
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode(), fp


def _status(r: dict) -> str:
    if r.get("ok"):
        return "available"
    stage, msg = r.get("stage"), r.get("message", "")
    if stage == "auth":
        return "forbidden" if "forbidden" in msg else "login_refused"
    return {"path": "no_stream", "network": "unreachable", "rtsp": "no_answer", "codec": "no_video", "stream": "no_picture", "frame": "no_picture"}.get(stage, "error")


def probe(db: Session, body: ProbeIn) -> dict:
    """Test ONE channel: network, RTSP login, stream, one real picture. Returns a small preview. Never raises for an unavailable channel."""
    host, port, user, pw = credentials(db, body)
    key = _key(_org(db), host, port, user)
    with _lock:
        until = _blocked.get(key, 0)
        if until > time.monotonic():
            return {"channel": body.channel, "status": "not_tested", "ok": False, "blocked": True, "retry_after_s": round(until - time.monotonic()),
                    "message": "Not tested: this recorder refused the login a moment ago and no further attempts are made until it is checked "
                               "(recorders lock an account after a few failed logins)."}
        if key in _busy:
            raise HTTPException(409, "This recorder is already being tested. Wait for it to finish.")
        _busy.add(key)
    try:
        src = cs.SourceIn(kind="nvr", host=host, port=port, vendor="dahua", channel=body.channel, stream="main", username=user, password=SecretStr(pw))
        _kind, url = cs.resolve(src)
        r = _probe_url(url, pw)
    finally:
        with _lock:
            _busy.discard(key)
    st = _status(r)
    with _lock:
        if st == "login_refused":  # a "forbidden" answer means the login WAS accepted
            _blocked[key] = time.monotonic() + LOGIN_BLOCK_S
        rev = _reviewed.setdefault(key, {"at": time.monotonic(), "channels": {}})
        rev["at"] = time.monotonic()
        rev["channels"][body.channel] = st
    if body.nvr_id:
        remember_picture(db, body.nvr_id, body.channel, st)
    out = {"channel": body.channel, "status": st, "ok": bool(r.get("ok")), "stage": r.get("stage"), "message": cs.scrub(r.get("message", ""), pw),
           "path": f"/cam/realmonitor?channel={body.channel}&subtype=0"}
    for k in ("preview", "fingerprint", "width", "height"):
        if k in r:
            out[k] = r[k]
    return out


def _probe_url(url: str, pw: str) -> dict:
    """The RTSP handshake first (so a refused login stops here, before any decoder logs in again), then one picture."""
    _s, host, port, path, user, _pw = cs._split(url)
    problem = cs._tcp(host, port)
    if problem:
        return {"ok": False, "stage": "network", "message": problem}
    hs = cs.rtsp_handshake(host, port, path, user, pw, min(5.0, float(settings.camera_test_timeout_s)))
    if not hs["ok"]:
        return hs
    cap = None
    try:
        cap = live.open_stream(url)
        if not cap.isOpened():
            return {"ok": False, "stage": "stream", "message": "The recorder answered RTSP correctly but the picture could not be opened (unusual video format, or the recorder allows no further viewers)."}
        frame = cs._read_one(cap, float(settings.camera_test_timeout_s))
        if frame is None:
            return {"ok": False, "stage": "frame", "message": "The stream opened but no picture arrived. The channel may have no camera connected or no signal."}
        preview, fp = _thumb(frame)
        h, w = frame.shape[:2]
        return {"ok": True, "stage": "frame", "message": f"A live picture was received ({w}x{h}).", "preview": preview, "fingerprint": fp, "width": w, "height": h}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "stage": "error", "message": cs.scrub(f"The channel test failed ({type(e).__name__}).", pw)}
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- mapping reviewed channels to cameras
def apply(db: Session, body: ApplyIn, actor: str) -> list[int]:
    """Map reviewed channels to cameras (existing ones, or new ones at a site the administrator chose). All or nothing. A camera that already
    shows that channel is left exactly as it is. Returns the ids to restart."""
    if not body.confirm:
        raise HTTPException(422, "Review the channels and confirm before applying.")
    host, port, user, pw = credentials(db, body)
    key = _key(_org(db), host, port, user)
    with _lock:
        rev = _reviewed.get(key)
    fresh = rev and time.monotonic() - rev["at"] <= REVIEW_VALID_S
    if not fresh:
        raise HTTPException(409, "Test the channels first (Discover), then apply. The last test is missing or too old.")
    chans = [m.channel for m in body.mappings]
    if len(set(chans)) != len(chans):
        raise HTTPException(409, "Each channel can be mapped to only one camera.")
    targets = [m.camera_id for m in body.mappings if m.camera_id]
    if len(set(targets)) != len(targets):
        raise HTTPException(409, "Each camera can use only one channel.")
    codes: list[str] = []
    plan: list[tuple[Mapping, Optional[Camera]]] = []
    for m in body.mappings:
        if bool(m.camera_id) == bool(m.new_camera):
            raise HTTPException(422, f"Channel {m.channel}: choose either an existing camera or a new one.")
        if rev["channels"].get(m.channel) != "available":
            raise HTTPException(409, f"Channel {m.channel} was not tested as available, so it cannot be mapped.")
        cam = None
        if m.camera_id:
            cam = db.get(Camera, m.camera_id)
            if cam is None:
                raise HTTPException(404, "Camera not found.")
            if cam.source_type not in ("none", "ip"):
                raise HTTPException(409, f"{cam.code} is a {cam.source_type} source and is left unchanged. Disconnect it first if it should become an NVR channel.")
            codes.append(cam.code)
        else:
            nc = m.new_camera
            code = nc.code.strip().upper()
            name = " ".join(nc.name.split())
            if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,15}", code):
                raise HTTPException(422, "The camera ID must be 2-16 letters, digits or hyphens, such as CAM-06.")
            if not name:
                raise HTTPException(422, f"Give the new camera {code} a name.")
            if not nc.branch_id or not db.get(Branch, nc.branch_id):
                raise HTTPException(422, f"Choose the existing site for the new camera {code}.")
            if db.scalar(select(Camera.id).where(Camera.code == code)):
                raise HTTPException(409, f"Another camera already uses the ID {code}.")
            codes.append(code)
        plan.append((m, cam))
    if len(set(codes)) != len(codes):
        raise HTTPException(409, "Two of the new cameras have the same ID.")
    urls = {}
    for m, _c in plan:
        src = cs.SourceIn(kind="nvr", host=host, port=port, vendor="dahua", channel=m.channel, stream=m.stream, username=user, password=SecretStr(pw))
        urls[m.channel] = cs.resolve(src)[1]
    mapped_ids = {c.id for _m, c in plan if c}
    final = {identity_of(urls[m.channel]): c.code if c else m.new_camera.code.strip().upper() for m, c in plan}
    for other in db.scalars(select(Camera).where(Camera.source_type == "ip")):
        if other.id in mapped_ids or not other.source_url_enc:
            continue
        ident = identity_of(crypto.decrypt_text(other.source_url_enc))
        if ident in final:
            raise HTTPException(409, f"{other.code} already shows that recorder channel; {final[ident]} would show the same camera. Map {other.code} too, or disconnect it.")
    ids: list[int] = []
    notes: list[tuple[str, str]] = []
    for m, cam in plan:
        if cam is not None and cam.source_type == "ip" and cam.source_url_enc:
            cur = crypto.decrypt_text(cam.source_url_enc)
            if identity_of(cur) == identity_of(urls[m.channel]) and cs._split(cur)[3] == cs._split(urls[m.channel])[3]:
                continue  # already shows exactly this channel and stream: nothing to change, no restart
        enc = crypto.encrypt_text(urls[m.channel])
        if cam is None:
            nc = m.new_camera
            district = " ".join((nc.district or "").split()) or None
            cam = Camera(code=nc.code.strip().upper(), name=" ".join(nc.name.split()), branch_id=nc.branch_id, source_type="ip", status="offline",
                         source_url_enc=enc, district=district)
            db.add(cam)
            db.flush()
            notes.append((f"camera {cam.code} created", f"new camera for recorder {host}:{port} channel {m.channel} stream={m.stream}"
                                                         f"{'; district label ' + district + ' (not confirmed)' if district else ''} (credentials are never recorded)"))
        else:
            cam.source_type, cam.source_url_enc, cam.status = "ip", enc, "offline"
            notes.append((f"camera {cam.code} mapped to recorder channel", f"host={host}:{port} channel={m.channel} stream={m.stream} (credentials are never recorded)"))
        ids.append(cam.id)
    db.commit()  # one commit: either every mapping is saved or none
    for cid in ids:
        health.reset(cid)
    for action, detail in notes:
        audit.log(db, actor, "admin", action, 200, detail)
    return ids
