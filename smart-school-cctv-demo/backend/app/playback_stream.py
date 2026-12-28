"""Browser playback of what a recorder stored: play, pause, seek, speed and several cameras at the same moment.

A browser cannot play a recorder's RTSP stream, so the SERVER opens the recorder's playback address, decodes it, and serves one JPEG per request
(the same delivery the live wall uses). Each viewer is a `Player`; the players of one request form a group that is controlled together, so
"seek" and "speed" apply to every camera at once (synchronized playback).

How the controls work, and what is NOT proven:
  * play / seek: the playback address is opened at the wanted time. The recorder streams at normal speed from there.
  * pause: the stream is closed and the position remembered; play opens it again at that position (a recorder keeps no pause state for us).
  * speed 0.5: frames are shown more slowly. Speed 2, 4, 8: the stream is re-opened every TICK_S seconds, jumping `speed x TICK_S` seconds
    ahead, so the picture advances in steps (an RTSP client cannot ask a recorder for faster delivery through OpenCV).
  * A failed open is shown with its reason and NOT retried by itself: nothing here can hammer a recorder's login. The next press of Play retries.
  * Players nobody polls are closed after PLAYBACK_IDLE_SECONDS, and at most PLAYBACK_MAX_SESSIONS exist at once (recorders limit viewers).
This has only run against a fake capture in tests. Whether a real recorder honours the address format, the time basis and the step-seeking is
unverified, and the capability report says so.
"""
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Callable, Optional
from urllib.parse import quote, urlsplit, urlunsplit

import cv2

from . import camerasetup as cs, live
from .config import settings

SPEEDS = (0.5, 1, 2, 4, 8)
TICK_S = 1.5                  # seconds between steps in fast modes
MAX_OPEN_HOURS = 6            # one open stream covers at most this much; Play again continues
DEFAULT_FPS = 25.0


def open_capture(url: str):
    """The seam tests replace. Production: the same RTSP opener the live wall uses (TCP/UDP options, timeouts)."""
    return live.open_stream(url)


def with_login(url: str, user: str, pw: str) -> str:
    sp = urlsplit(url)
    return urlunsplit((sp.scheme, f"{quote(user, safe='')}:{quote(pw, safe='')}@{sp.hostname}{':' + str(sp.port) if sp.port else ''}", sp.path, sp.query, ""))


class PlaybackError(Exception):
    """A request that cannot be served (limit reached, unknown player). The message is shown as it is."""


class Player(threading.Thread):
    def __init__(self, pid: str, org: int, user: str, channel: int, label: str, build_url: Callable[[datetime, datetime], str], secrets: tuple,
                 start: datetime, speed: float = 1.0):
        super().__init__(daemon=True, name=f"playback-{pid}")
        self.pid, self.org, self.user, self.channel, self.label = pid, org, user, channel, label
        self.build_url, self.secrets = build_url, secrets
        self.pos, self.speed, self.paused = start, speed, False
        self.state, self.message, self.jpeg = "opening", "", None
        self.frames = 0
        self.last_poll = time.monotonic()
        self._seek: Optional[datetime] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.failed = False
        self._limit = start + timedelta(hours=MAX_OPEN_HOURS)

    # -- commands (called from requests) ------------------------------------------------------------------------------------------
    def command(self, action: str, position: Optional[datetime] = None, speed: Optional[float] = None) -> None:
        with self._lock:
            if action == "pause":
                self.paused = True
                if self.state in ("playing", "opening"):
                    self.state = "paused"
            elif action == "play":
                self.paused, self.failed = False, False
                self.message = ""
                self.state = "opening"
            elif action == "seek" and position is not None:
                self._seek, self.pos, self.failed = position, position, False
                self.message = ""
                if not self.paused:
                    self.state = "opening"
            elif action == "speed" and speed is not None:
                self.speed = speed
                self._seek = self.pos  # re-open in the new mode
            self.last_poll = time.monotonic()
        self._wake.set()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()

    def touch(self) -> None:
        self.last_poll = time.monotonic()

    def info(self) -> dict:
        return {"id": self.pid, "channel": self.channel, "label": self.label, "state": self.state, "message": self.message, "speed": self.speed,
                "position": self.pos.isoformat() + "Z", "frames": self.frames, "has_picture": self.jpeg is not None}

    # -- the worker ---------------------------------------------------------------------------------------------------------------
    def _fail(self, text: str) -> None:
        self.state, self.message, self.failed = "error", cs.scrub(text, *self.secrets)[:300], True

    def _publish(self, frame) -> None:
        h, w = frame.shape[:2]
        mw = settings.live_preview_max_width
        if w > mw:
            frame = cv2.resize(frame, (mw, max(1, round(h * mw / w))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            self.jpeg = buf.tobytes()
            self.frames += 1
            if self.state in ("opening", "playing"):
                self.state, self.message = "playing", ""

    def _open(self, at: datetime):
        self._limit = at + timedelta(hours=MAX_OPEN_HOURS)
        return open_capture(self.build_url(at, self._limit))

    def run(self) -> None:
        cap, fps, next_t = None, DEFAULT_FPS, time.monotonic()

        def drop():
            nonlocal cap
            if cap is not None:
                try:
                    cap.release()
                except Exception:  # noqa: BLE001
                    pass
                cap = None
        try:
            while not self._stop.is_set():
                if time.monotonic() - self.last_poll > settings.playback_idle_s:
                    self.state, self.message = "closed", "Closed because nobody was watching."
                    break
                with self._lock:
                    paused, failed, seek, speed = self.paused, self.failed, self._seek, self.speed
                    self._seek = None
                if seek is not None:
                    drop()
                if paused or failed:
                    drop()
                    self._wake.wait(0.2)
                    self._wake.clear()
                    continue
                try:
                    if speed > 1:  # stepped fast play
                        drop()
                        cap = self._open(self.pos)
                        if not cap.isOpened():
                            self._fail("The recorder did not open the recording at this time (no recording there, or the recorder refused).")
                            continue
                        ok, frame = cap.read()
                        drop()
                        if not ok or frame is None:
                            self._fail("The recorder opened the recording but sent no picture.")
                            continue
                        self._publish(frame)
                        self.pos += timedelta(seconds=speed * TICK_S)
                        self._wake.wait(TICK_S)
                        self._wake.clear()
                        continue
                    if cap is None:
                        cap = self._open(self.pos)
                        if not cap.isOpened():
                            drop()
                            self._fail("The recorder did not open the recording at this time (no recording there, the time format may differ on this model, or the recorder refused).")
                            continue
                        got = cap.get(cv2.CAP_PROP_FPS)
                        fps = got if got and 1 <= got <= 120 else DEFAULT_FPS
                        next_t = time.monotonic()
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        drop()
                        if self.pos >= self._origin_end():
                            self.state, self.message = "ended", "End of this recording stretch. Press Play to continue."
                            self.paused = True
                        else:
                            self._fail("The recording stopped: the recorder has nothing more here, or the connection dropped.")
                        continue
                    self._publish(frame)
                    self.pos += timedelta(seconds=1.0 / fps)
                    next_t += 1.0 / fps / speed  # keep to the chosen speed even if the recorder sends faster
                    wait = next_t - time.monotonic()
                    if wait > 0:
                        self._wake.wait(min(wait, 1.0))
                        self._wake.clear()
                    else:
                        next_t = time.monotonic()
                except Exception as e:  # noqa: BLE001
                    drop()
                    self._fail(f"Playback failed ({type(e).__name__}).")
        finally:
            drop()
            if self.state not in ("error", "closed", "ended"):
                self.state = "closed"

    def _origin_end(self) -> datetime:
        return self._limit - timedelta(seconds=5)  # a read failure is "the end" only when the stream really reached the end time it was opened with


class Manager:
    def __init__(self):
        self.players: dict[str, Player] = {}
        self.groups: dict[str, dict] = {}
        self._lock = threading.Lock()

    def _reap(self) -> None:
        for pid in [p for p, pl in self.players.items() if not pl.is_alive() and pl.state in ("closed",)]:
            self.players.pop(pid, None)
        live_ids = set(self.players)
        for gid in [g for g, v in self.groups.items() if not (set(v["players"]) & live_ids)]:
            self.groups.pop(gid, None)

    def count(self) -> int:
        with self._lock:
            self._reap()
            return sum(1 for p in self.players.values() if p.is_alive())

    def create(self, org: int, user: str, entries: list[dict], start: datetime, speed: float = 1.0) -> str:
        """entries: [{"channel", "label", "build_url", "secrets"}]. All players start at the same moment (a group)."""
        if speed not in SPEEDS:
            raise PlaybackError(f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
        with self._lock:
            self._reap()
            alive = sum(1 for p in self.players.values() if p.is_alive())
            if alive + len(entries) > settings.playback_max_sessions:
                raise PlaybackError(f"At most {settings.playback_max_sessions} playback streams can run at once (a recorder limits how many streams it serves). Close one first.")
            gid = uuid.uuid4().hex[:12]
            ids = []
            for e in entries:
                pid = uuid.uuid4().hex[:12]
                pl = Player(pid, org, user, e["channel"], e["label"], e["build_url"], tuple(e.get("secrets", ())), start, speed)
                self.players[pid] = pl
                ids.append(pid)
            self.groups[gid] = {"org": org, "user": user, "players": ids, "start": start}
            for pid in ids:
                self.players[pid].start()
            return gid

    def _group(self, gid: str, org: int) -> tuple[dict, list[Player]]:
        g = self.groups.get(gid)
        if not g or g["org"] != org:
            raise PlaybackError("No such playback.")
        return g, [self.players[p] for p in g["players"] if p in self.players]

    def control(self, gid: str, org: int, action: str, position: Optional[datetime] = None, speed: Optional[float] = None) -> dict:
        if action not in ("play", "pause", "seek", "speed"):
            raise PlaybackError("Unknown action.")
        if action == "seek" and position is None:
            raise PlaybackError("Give the time to jump to.")
        if action == "speed" and speed not in SPEEDS:
            raise PlaybackError(f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
        with self._lock:
            _g, pls = self._group(gid, org)
        for p in pls:
            p.command(action, position, speed)
        return self.status(gid, org)

    def status(self, gid: str, org: int) -> dict:
        with self._lock:
            g, pls = self._group(gid, org)
        for p in pls:
            p.touch()
        return {"group": gid, "players": [p.info() for p in pls]}

    def frame(self, gid: str, pid: str, org: int) -> Optional[bytes]:
        with self._lock:
            _g, pls = self._group(gid, org)
        for p in pls:
            if p.pid == pid:
                p.touch()
                return p.jpeg
        raise PlaybackError("No such playback.")

    def close(self, gid: str, org: int) -> None:
        with self._lock:
            g, pls = self._group(gid, org)
        for p in pls:
            p.close()
        with self._lock:
            self.groups.pop(gid, None)
            for p in pls:
                self.players.pop(p.pid, None)

    def close_all(self) -> None:
        with self._lock:
            pls = list(self.players.values())
            self.players.clear()
            self.groups.clear()
        for p in pls:
            p.close()


manager = Manager()
