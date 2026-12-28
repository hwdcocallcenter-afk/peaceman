"""Recorder (NVR) playback: one adapter per vendor behind a single interface, so playback, export and later features never depend on a brand.

An adapter says honestly what it can do (`capabilities`) and every operation either works or raises `Unsupported` with a message an operator can read.
Nothing here pretends: the Dahua adapter is written against Dahua's documented HTTP API and has NOT been verified on a real recorder yet. The mock
adapter exists only so the software can be tested without hardware; it is not registered unless a test registers it, and a test that passes on it is
a software test, never evidence that a recorder works.

Times: callers use naive UTC. A recorder talks in its own local clock, so the adapter converts with `settings.recorder_timezone` (default: the display
zone). A wrong recorder clock or zone shifts every result by the same amount, which is why the zone is stated back to the operator.
"""
import hashlib
import http.client
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from . import camerasetup as cs
from .config import settings

MAX_SEARCH_DAYS = 31
MAX_EXPORT_SECONDS = 30 * 60
MAX_EXPORT_BYTES = 2 * 1024 ** 3 - 1
MAX_RESULTS = 500


class Unsupported(Exception):
    """The recorder (or this adapter) cannot do what was asked. The message is shown to the operator as it is."""


class NoCamera(Exception):
    """The recorder refuses to list recordings for this channel because no camera is set up on it (a Dahua recorder answers HTTP 400). This is about ONE channel:
    the recorder itself is reachable, and the other channels must still be read."""


class RecorderError(Exception):
    """The recorder was reached but the operation failed (login refused, network, unexpected answer)."""


@dataclass
class Recording:
    channel: int
    start: datetime          # naive UTC
    end: datetime
    kind: str = "continuous"  # continuous | motion | alarm | unknown
    size_bytes: Optional[int] = None

    def d(self) -> dict:
        return {"channel": self.channel, "start": self.start.isoformat() + "Z", "end": self.end.isoformat() + "Z", "kind": self.kind,
                "size_bytes": self.size_bytes, "seconds": int((self.end - self.start).total_seconds())}


@dataclass
class SearchOutcome:
    """A recording search that says whether it is COMPLETE. `truncated` is True when the recorder had more files than could be read."""
    recs: list
    truncated: bool = False


@dataclass
class Export:
    path: Path
    size: int
    sha256: str
    extension: str
    browser_playable: bool


def zone() -> ZoneInfo:
    try:
        return ZoneInfo(settings.recorder_timezone or settings.display_timezone)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def to_local(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc).astimezone(zone()).replace(tzinfo=None)


def from_local(dt: datetime) -> datetime:
    return dt.replace(tzinfo=zone()).astimezone(timezone.utc).replace(tzinfo=None)


def merge(items: list[Recording], gap_s: float = 2.0) -> list[Recording]:
    """Touching or overlapping pieces of the same channel become one period, so a timeline shows periods, not thousands of 1-minute files."""
    out: list[Recording] = []
    for r in sorted(items, key=lambda x: (x.channel, x.start)):
        last = out[-1] if out else None
        if last and last.channel == r.channel and last.kind == r.kind and (r.start - last.end).total_seconds() <= gap_s:
            last.end = max(last.end, r.end)
            last.size_bytes = (last.size_bytes or 0) + (r.size_bytes or 0) if (last.size_bytes is not None or r.size_bytes is not None) else None
        else:
            out.append(Recording(r.channel, r.start, r.end, r.kind, r.size_bytes))
    return out


def check_range(start: datetime, end: datetime, max_seconds: Optional[float] = None) -> None:
    if end <= start:
        raise ValueError("The end time must be after the start time.")
    if max_seconds is not None and (end - start).total_seconds() > max_seconds:
        raise ValueError(f"Choose at most {int(max_seconds // 60)} minutes for one clip.")
    if (end - start) > timedelta(days=MAX_SEARCH_DAYS):
        raise ValueError(f"Search at most {MAX_SEARCH_DAYS} days at a time.")


class Adapter:
    vendor = "generic"

    def __init__(self, host: str, http_port: int, username: str, password: str):
        self.host, self.http_port, self.username, self.password = host, http_port, username, password

    def capabilities(self) -> dict:
        """feature -> {"supported": bool, "verified_on_hardware": bool, "note": str}. Never claims more than is implemented."""
        raise NotImplementedError

    def search(self, channel: int, start: datetime, end: datetime) -> list[Recording]:
        raise Unsupported("This recorder type cannot search recordings yet.")

    def search_checked(self, channel: int, start: datetime, end: datetime) -> SearchOutcome:
        """search() plus an honest completeness flag. Vendors that can page past a cap override this; the default trusts search()."""
        return SearchOutcome(self.search(channel, start, end), False)

    def clock(self) -> datetime:
        """The recorder's own time as naive UTC (a wrong clock or zone shifts every recording)."""
        raise Unsupported("This recorder type does not report its clock yet.")

    def schedule(self, channel: int) -> dict:
        """The recording schedule of a channel: {"mode", "always", "days": {0..6: [{"start", "end", "kinds"}]}}."""
        raise Unsupported("This recorder type does not report its recording schedule yet.")

    def schedules(self, channels: list[int]) -> dict:
        """channel -> schedule dict, or the Exception that explains why not. One request set for all channels where the recorder allows it."""
        out: dict = {}
        for c in channels:
            try:
                out[c] = self.schedule(c)
            except (Unsupported, RecorderError) as e:
                out[c] = e
        return out

    def storage(self) -> dict:
        raise Unsupported("This recorder type does not report storage yet.")

    def export(self, channel: int, start: datetime, end: datetime, dest_dir: Path, name: str) -> Export:
        raise Unsupported("This recorder type cannot export clips yet.")

    def playback_url(self, channel: int, start: datetime, end: datetime, rtsp_port: int = 554) -> Optional[str]:
        """The recorder's RTSP playback address WITHOUT a login (the server adds it when it opens the stream). Never sent to a browser."""
        return None


def cap(supported: bool, note: str, verified: bool = False) -> dict:
    return {"supported": supported, "verified_on_hardware": verified, "note": note}


# ---------------------------------------------------------------- Dahua (documented HTTP API; not yet verified on real hardware)
class DahuaAdapter(Adapter):
    vendor = "dahua"
    FMT = "%Y-%m-%d %H:%M:%S"
    TYPE_MAP = {"video": "continuous", "motion": "motion", "alarm": "alarm"}

    def capabilities(self) -> dict:
        n = "Written from Dahua's documented HTTP API. Not yet verified on a real recorder."
        return {"search": cap(True, n), "calendar": cap(True, "Derived from the search results."), "export": cap(True, n + " The clip is the recorder's own format (usually .dav), which a browser cannot play; it needs the recorder's player or a converter."),
                "storage": cap(True, n), "recording_schedule": cap(True, n + " Read only: the schedule is shown, never changed from here."),
                "synchronized_playback": cap(True, "The server opens one playback stream per camera and moves them together. " + n + " Several streams at once may exceed what the recorder allows."),
                "browser_playback": cap(True, "The server opens the recorder's RTSP playback address and shows it picture by picture (play, pause, seek, speed; speeds above 1x step forward). "
                                              "Whether this recorder accepts that address and time format is NOT verified yet.")}

    def _get(self, path: str) -> str:
        from . import nvr
        try:
            st, body = nvr.http_get(self.host, self.http_port, path, self.username, self.password)
        except OSError as e:
            raise RecorderError(f"The recorder did not answer ({type(e).__name__}).") from e
        if st == 401:
            raise RecorderError("The recorder refused the login.")
        if st != 200:
            raise RecorderError(f"The recorder answered HTTP {st} to a recording request.")
        return body

    def search(self, channel: int, start: datetime, end: datetime) -> list[Recording]:
        return self.search_checked(channel, start, end).recs

    def search_checked(self, channel: int, start: datetime, end: datetime) -> SearchOutcome:
        """One search; when the recorder has more files than the cap allows, the period is halved (down to an hour) and the halves are read separately,
        so a busy recorder is listed completely. Anything still capped at one hour is reported as truncated, never silently shortened."""
        check_range(start, end)
        recs, truncated = self._search_once(channel, start, end)
        if not truncated or (end - start) <= timedelta(hours=1):
            return SearchOutcome(recs, truncated)
        mid = start + (end - start) / 2
        a, b = self.search_checked(channel, start, mid), self.search_checked(channel, mid, end)
        seen, merged = set(), []
        for r in a.recs + b.recs:  # a file that straddles the midpoint is in both halves
            k = (r.start, r.end, r.kind)
            if k not in seen:
                seen.add(k)
                merged.append(r)
        return SearchOutcome(merged, a.truncated or b.truncated)

    def _search_once(self, channel: int, start: datetime, end: datetime) -> tuple[list[Recording], bool]:
        base = "/cgi-bin/mediaFileFind.cgi?action="
        m = re.search(r"result=(\d+)", self._get(base + "factory.create"))
        if not m:
            raise RecorderError("The recorder did not start a recording search.")
        obj = m.group(1)
        out: list[Recording] = []
        more = False
        try:
            q = (f"{base}findFile&object={obj}&condition.Channel={channel}&condition.StartTime={to_local(start).strftime(self.FMT).replace(' ', '%20')}"
                 f"&condition.EndTime={to_local(end).strftime(self.FMT).replace(' ', '%20')}&condition.Types[0]=dav")
            try:
                self._get(q)
            except RecorderError as e:
                if "HTTP 400" in str(e):  # verified on a real recorder: channels without a camera are refused with 400, channels with one are listed
                    raise NoCamera(f"The recorder has no camera on channel {channel}: it refuses to list recordings for it.") from e
                raise
            while len(out) < MAX_RESULTS:
                text = self._get(f"{base}findNextFile&object={obj}&count=100")
                kv = _kv(text)
                found = int(kv.get("found", "0") or 0)
                for i in range(found):
                    s, e = kv.get(f"items[{i}].StartTime"), kv.get(f"items[{i}].EndTime")
                    if not s or not e:
                        continue
                    kind = self.TYPE_MAP.get(kv.get(f"items[{i}].Flags[0]", "").lower(), "continuous")
                    ln = kv.get(f"items[{i}].Length", "")
                    out.append(Recording(channel, from_local(datetime.strptime(s, self.FMT)), from_local(datetime.strptime(e, self.FMT)), kind,
                                         int(ln) if ln.isdigit() else None))
                more = found >= 100
                if not more:
                    break
        finally:
            for act in ("close", "destroy"):
                try:
                    self._get(f"{base}{act}&object={obj}")
                except (RecorderError, Unsupported):
                    pass
        return out, more and len(out) >= MAX_RESULTS

    def clock(self) -> datetime:
        m = re.search(r"result=(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", self._get("/cgi-bin/global.cgi?action=getCurrentTime"))
        if not m:
            raise RecorderError("The recorder did not report its clock.")
        return from_local(datetime.strptime(m.group(1), self.FMT))

    KIND_BITS = ((1, "continuous"), (2, "motion"), (4, "alarm"))  # the mask in a TimeSection (unverified on a real recorder)

    def schedule(self, channel: int) -> dict:
        r = self.schedules([channel])[channel]
        if isinstance(r, Exception):
            raise r
        return r

    def schedules(self, channels: list[int]) -> dict:
        kv = _kv(self._get("/cgi-bin/configManager.cgi?action=getConfig&name=Record"))
        try:
            mk = _kv(self._get("/cgi-bin/configManager.cgi?action=getConfig&name=RecordMode"))
        except (RecorderError, Unsupported):
            mk = {}
        out: dict = {}
        for channel in channels:
            idx = channel - 1  # Dahua numbers its configuration tables from 0 (unverified)
            if not any(k.startswith(f"table.Record[{idx}]") for k in kv):
                out[channel] = RecorderError("The recorder returned no recording schedule for this channel.")
                continue
            days: dict[int, list] = {}
            for k, v in kv.items():
                m = re.fullmatch(rf"table\.Record\[{idx}\]\.TimeSection\[(\d)\]\[\d+\]", k)
                if not m:
                    continue
                mask, _, rng = v.partition(" ")
                start_s, _, end_s = rng.partition("-")
                if not mask.isdigit() or int(mask) == 0 or not rng or start_s == end_s:
                    continue
                days.setdefault(int(m.group(1)), []).append({"start": start_s, "end": end_s, "kinds": [n for b, n in self.KIND_BITS if int(mask) & b]})
            mode = {"0": "automatic", "1": "manual", "2": "stopped"}.get(mk.get(f"table.RecordMode[{idx}].Mode", ""), "unknown")
            always = len(days) == 7 and all(any(s["start"] == "00:00:00" and s["end"] in ("23:59:59", "24:00:00") for s in v) for v in days.values())
            out[channel] = {"channel": channel, "mode": mode, "always": always, "days": {d: days[d] for d in sorted(days)}}
        return out

    def storage(self) -> dict:
        kv = _kv(self._get("/cgi-bin/storageDevice.cgi?action=getDeviceAllInfo"))
        total = used = 0
        disks = 0
        for k, v in kv.items():
            if re.fullmatch(r"list\.info\[\d+\]\.Detail\[\d+\]\.TotalBytes", k):
                total += int(float(v))
                disks += 1
            elif re.fullmatch(r"list\.info\[\d+\]\.Detail\[\d+\]\.UsedBytes", k):
                used += int(float(v))
        if not disks:
            raise RecorderError("The recorder reported no storage devices.")
        return {"disks": disks, "total_bytes": total, "used_bytes": used, "free_bytes": max(0, total - used)}

    def playback_url(self, channel: int, start: datetime, end: datetime, rtsp_port: int = 554) -> Optional[str]:
        return dahua_playback_address(self.host, rtsp_port, channel, start, end)

    def export(self, channel: int, start: datetime, end: datetime, dest_dir: Path, name: str) -> Export:
        check_range(start, end, MAX_EXPORT_SECONDS)
        path = ("/cgi-bin/loadfile.cgi?action=startLoad&channel=%d&startTime=%s&endTime=%s&subtype=0"
                % (channel, to_local(start).strftime(self.FMT).replace(" ", "%20"), to_local(end).strftime(self.FMT).replace(" ", "%20")))
        dest = dest_dir / (name + ".dav")
        h = hashlib.sha256()
        size = 0
        try:
            with open(dest, "wb") as f:
                for chunk in _digest_stream(self.host, self.http_port, path, self.username, self.password):
                    size += len(chunk)
                    if size > MAX_EXPORT_BYTES:
                        raise RecorderError("The clip is larger than the allowed export size.")
                    h.update(chunk)
                    f.write(chunk)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        if size == 0:
            dest.unlink(missing_ok=True)
            raise RecorderError("The recorder returned no data for that period (nothing recorded, or the format is not exportable this way).")
        return Export(dest, size, h.hexdigest(), ".dav", False)


def dahua_playback_address(host: str, rtsp_port: int, channel: int, start: datetime, end: datetime) -> str:
    """Dahua's RTSP playback address, without a login. Times are the recorder's own clock unless NVR_PLAYBACK_RTSP_TIME=utc (not confirmed on a real device)."""
    fmt = "%Y_%m_%d_%H_%M_%S"
    a, b = (start, end) if settings.nvr_playback_rtsp_time == "utc" else (to_local(start), to_local(end))
    return f"rtsp://{host}:{rtsp_port}/cam/playback?channel={channel}&starttime={a.strftime(fmt)}&endtime={b.strftime(fmt)}"


def _kv(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        k, sep, v = line.strip().partition("=")
        if sep:
            out[k] = v
    return out


def _digest_stream(host: str, port: int, path: str, user: str, pw: str, timeout: float = 20.0):
    def open_(headers: dict):
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", path, headers={"User-Agent": "smart-cctv", "Connection": "close", **headers})
        return conn, conn.getresponse()
    conn, r = open_({})
    try:
        if r.status == 401:
            chal = r.headers.get_all("WWW-Authenticate") or []
            r.read()
            conn.close()
            ah = cs._auth_header("\r\n".join(f"WWW-Authenticate: {c}" for c in chal), "GET", path, user, pw)
            if not ah:
                raise RecorderError("The recorder refused the login.")
            conn, r = open_({"Authorization": ah})
        if r.status == 401:
            raise RecorderError("The recorder refused the login.")
        if r.status != 200:
            raise RecorderError(f"The recorder answered HTTP {r.status} to the export request.")
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                return
            yield chunk
    except OSError as e:
        raise RecorderError(f"The recorder connection failed ({type(e).__name__}).") from e
    finally:
        conn.close()


# ---------------------------------------------------------------- registry
_FACTORIES: dict[str, Callable[..., Adapter]] = {"dahua": DahuaAdapter}


def register(vendor: str, factory: Callable[..., Adapter]) -> None:
    """Add a vendor. Production code registers real vendors above; tests register the mock."""
    _FACTORIES[vendor] = factory


def unregister(vendor: str) -> None:
    _FACTORIES.pop(vendor, None)


def adapter_for(vendor: str, host: str, http_port: int, username: str, password: str) -> Adapter:
    f = _FACTORIES.get((vendor or "").lower())
    if f is None:
        raise Unsupported(f"Recorder type '{vendor}' is not supported yet. Supported: {', '.join(sorted(_FACTORIES))}.")
    return f(host, http_port, username, password)


def calendar_days(recs: list[Recording]) -> list[str]:
    """Local calendar days (recorder zone) that have any recording."""
    days: set[str] = set()
    for r in recs:
        d = to_local(r.start).date()
        last = to_local(r.end - timedelta(seconds=1)).date() if r.end > r.start else d
        while d <= last:
            days.add(d.isoformat())
            d += timedelta(days=1)
    return sorted(days)
