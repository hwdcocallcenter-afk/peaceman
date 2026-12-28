"""Automatic recording discovery (requirement R-01): find out what a recorder already holds, keep that list fresh, and let Playback read it WITHOUT asking the
recorder again.

Only METADATA is read (when a stretch started, when it ended, what triggered it). No video is copied: the recorder stays the source of every picture and
is asked for the video only when someone presses Play. The result is `recording_index` (merged stretches per channel per recorder-local day) and
`recording_scan_state` (how far to trust it, and the honest reason when a scan could not run).

Load on the recorder is kept low on purpose:
  * a recorder is scanned only when its own switch (`scan_enabled`) is on; it starts OFF until the feature has been verified on the real recorder;
  * one recorder at a time, one day-search every RECORDING_SCAN_GAP_S seconds, newest days first;
  * after the first scan only today (and once after midnight yesterday) is read again; one older day is re-checked per day, so footage the recorder has
    overwritten disappears from the index;
  * a refused login stops the scan of that recorder and is not retried for the same time as every other login in the app (nvr.LOGIN_BLOCK_S);
  * a failed scan is reported and retried only at the next interval: there is no retry loop.
The first Dahua scan is unverified on a real recorder (see recorders.DahuaAdapter); this module only trusts what an adapter returns.
"""
import logging
import queue
import threading
import time
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import crypto, nvr, recorders
from . import db as dbm
from .config import settings
from .db import NvrDevice, RecordingIndex, RecordingScanState, utcnow

log = logging.getLogger("recscan")
CLOCK_WARN_S = 120      # the recorder's clock may differ from this server's by this much before the operator is warned
STALE_FACTOR = 3        # an index older than this many scan intervals is shown as "stale"
NOT_SCANNED_MESSAGE = "Not scanned yet."


# ---------------------------------------------------------------- time
def local_today(now: datetime) -> date:
    return recorders.to_local(now).date()


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """UTC start and end of a recorder-local day."""
    s = datetime(day.year, day.month, day.day)
    return recorders.from_local(s), recorders.from_local(s + timedelta(days=1))


# ---------------------------------------------------------------- the index
def _state(db: Session, d: NvrDevice, channel: int) -> RecordingScanState:
    st = db.scalar(select(RecordingScanState).where(RecordingScanState.nvr_id == d.id, RecordingScanState.channel == channel))
    if st is None:
        st = RecordingScanState(nvr_id=d.id, channel=channel)
        db.add(st)
        db.flush()
    return st


def replace_day(db: Session, d: NvrDevice, channel: int, day: date, recs: list, now: datetime) -> int:
    """Make the index of one recorder-local day exactly what the recorder just said (a stretch that crosses midnight is cut at it)."""
    s0, s1 = day_bounds(day)
    clipped = []
    for r in recs:
        a, b = max(r.start, s0), min(r.end, s1)
        if b > a:
            clipped.append(recorders.Recording(channel, a, b, r.kind, r.size_bytes))
    periods = recorders.merge(clipped)
    db.execute(delete(RecordingIndex).where(RecordingIndex.nvr_id == d.id, RecordingIndex.channel == channel, RecordingIndex.day == day.isoformat()))
    for p in periods:
        db.add(RecordingIndex(nvr_id=d.id, channel=channel, start_at=p.start, end_at=p.end, kind=p.kind, size_bytes=p.size_bytes, day=day.isoformat(), scanned_at=now))
    return len(periods)


def read_periods(db: Session, d: NvrDevice, channel: int, start: datetime, end: datetime) -> list:
    rows = db.scalars(select(RecordingIndex).where(RecordingIndex.nvr_id == d.id, RecordingIndex.channel == channel, RecordingIndex.end_at > start,
                                                   RecordingIndex.start_at < end).order_by(RecordingIndex.start_at)).all()
    return [recorders.Recording(r.channel, max(r.start_at, start), min(r.end_at, end), r.kind, r.size_bytes) for r in rows]


def read_days(db: Session, d: NvrDevice, channel: int, year: int, month: int) -> list[str]:
    prefix = f"{year:04d}-{month:02d}-"
    return sorted(db.scalars(select(RecordingIndex.day).where(RecordingIndex.nvr_id == d.id, RecordingIndex.channel == channel,
                                                             RecordingIndex.day.like(prefix + "%")).distinct()).all())


def covers(db: Session, d: NvrDevice, channel: int, start: datetime) -> Optional[RecordingScanState]:
    """The scan state when the index reaches back to `start`, otherwise None (the caller then asks the recorder directly)."""
    if not d.scan_enabled:
        return None
    st = db.scalar(select(RecordingScanState).where(RecordingScanState.nvr_id == d.id, RecordingScanState.channel == channel))
    if st is None or st.covered_from is None or st.covered_from > start or st.last_ok_at is None:
        return None
    return st


def indexed(db: Session, d: NvrDevice, channel: int) -> Optional[RecordingScanState]:
    """The scan state when this channel has an index at all (however far back it reaches), otherwise None."""
    if not d.scan_enabled:
        return None
    st = db.scalar(select(RecordingScanState).where(RecordingScanState.nvr_id == d.id, RecordingScanState.channel == channel))
    return st if st is not None and st.covered_from is not None and st.last_ok_at is not None else None


def channel_status(db: Session, d: NvrDevice, channel: int, scanning: bool = False, now: Optional[datetime] = None) -> dict:
    """What the operator is told about one channel's index: never an empty calendar standing in for "unknown"."""
    now = now or utcnow()
    st = db.scalar(select(RecordingScanState).where(RecordingScanState.nvr_id == d.id, RecordingScanState.channel == channel))
    out = {"channel": channel, "status": "never_scanned", "message": NOT_SCANNED_MESSAGE, "as_of": None, "covered_from": None, "partial_days": [],
           "clock_offset_s": None, "clock_warning": False, "periods": 0}
    if not d.scan_enabled:
        out.update(status="disabled", message="Automatic recording discovery is switched off for this recorder.")
    if st is not None:
        out.update(status=st.status, message=st.message, as_of=st.last_ok_at.isoformat() + "Z" if st.last_ok_at else None,
                   covered_from=st.covered_from.isoformat() + "Z" if st.covered_from else None, partial_days=[x for x in st.partial_days.split(",") if x],
                   clock_offset_s=st.clock_offset_s, clock_warning=st.clock_offset_s is not None and abs(st.clock_offset_s) > CLOCK_WARN_S)
        out["periods"] = db.scalar(select(func.count(RecordingIndex.id)).where(RecordingIndex.nvr_id == d.id, RecordingIndex.channel == channel)) or 0
        if st.status == "ok":
            if st.last_ok_at and (now - st.last_ok_at).total_seconds() > STALE_FACTOR * settings.recording_scan_interval_s:
                out.update(status="stale", message="The index has not been refreshed for a while; the recorder may be unreachable.")
            elif out["partial_days"]:
                out.update(status="partial", message=f"Some days could not be listed completely: {', '.join(out['partial_days'][:5])}.")
            elif out["periods"] == 0:
                out.update(status="no_recordings", message="The recorder reports no recordings on this channel in the scanned period.")
    if scanning and out["status"] != "channel_empty":  # an empty channel is not read, so it is never "being read"
        out.update(status="scanning", message="Reading the recorder's recording list...")
    return out


# ---------------------------------------------------------------- planning and one scan
def scan_channels(db: Session, d: NvrDevice) -> list[tuple[int, str]]:
    """(channel, what the recorder says about it): from the last channel discovery, else the channels that cameras already show, else nothing (never invented)."""
    import json
    try:
        listed = json.loads(d.channels_json or "[]")
    except ValueError:
        listed = []
    if listed:
        return [(int(c["channel"]), c.get("state", "unknown")) for c in listed]
    mapped = sorted(nvr._cameras_on(db, d))
    if mapped:
        return [(c, "unknown") for c in mapped]
    if d.channel_count:
        return [(c, "unknown") for c in range(1, d.channel_count + 1)]
    return []


def plan_days(st: Optional[RecordingScanState], today: date, now: datetime) -> list[date]:
    """Which recorder-local days to read, in this order: today, yesterday (once after midnight), older days not yet scanned (newest first), and one re-check."""
    days = [today]
    today_start, _ = day_bounds(today)
    first_run = st is None or st.covered_from is None
    if first_run or st.last_ok_at is None or st.last_ok_at < today_start:
        days.append(today - timedelta(days=1))  # the last read of yesterday happens after it has ended
        n = max(1, settings.recording_backfill_days)
        if not first_run and n > 2:
            days.append(today - timedelta(days=2 + today.toordinal() % max(1, n - 2)))  # one older day per day: overwritten footage drops out
    n = max(1, settings.recording_backfill_days)
    for k in range(2, n):
        day = today - timedelta(days=k)
        if first_run or day_bounds(day)[0] < st.covered_from:
            days.append(day)
    seen, out = set(), []
    for x in days:
        if x not in seen and x <= today:
            seen.add(x)
            out.append(x)
    return out


def _mark(db: Session, d: NvrDevice, channels, status: str, message: str, now: datetime) -> None:
    for ch in channels:
        st = _state(db, d, ch)
        st.status, st.message, st.last_scan_at = status, message[:300], now
    db.commit()


def run_scan(db: Session, d: NvrDevice, only_channel: Optional[int] = None, wait: Optional[Callable[[float], bool]] = None, now: Optional[datetime] = None) -> dict:
    """One scan of a recorder (all its channels, or one). `wait(seconds)` pauses between day-searches and returns True when the scan must stop.
    Returns {"channels", "days", "stopped", "failed"}. Never raises for a recorder problem: the problem is stored in the scan state and shown."""
    now = now or utcnow()
    org = db.info.get("org_id")
    key = nvr._key(org, d.host, d.port, d.username)
    chans = [(c, s) for c, s in scan_channels(db, d) if only_channel in (None, c)]
    summary = {"channels": len(chans), "days": 0, "stopped": False, "failed": None}
    if not chans:
        return {**summary, "failed": "no channels known: discover the recorder's channels first"}
    live = [c for c, s in chans if s not in ("empty", "offline")]
    _mark(db, d, [c for c, s in chans if s in ("empty", "offline")], "channel_empty", "The recorder reports no camera on this channel, so it was not read.", now)
    if (left := nvr._blocked_for(key)):
        _mark(db, d, live, "login_refused", f"The recorder refused the login a moment ago; scanning is paused for {round(left)} s so the account is not locked.", now)
        return {**summary, "failed": "login_refused"}
    try:
        adapter = recorders.adapter_for(d.vendor, d.host, d.http_port, d.username, crypto.decrypt_text(d.password_enc))
    except recorders.Unsupported as e:
        _mark(db, d, live, "unsupported_api", str(e), now)
        return {**summary, "failed": "unsupported_api"}

    def fail(e: Exception, remaining) -> dict:
        db.rollback()
        text = str(e)
        if isinstance(e, recorders.Unsupported):
            status = "unsupported_api"
        elif "refused the login" in text:
            status = "login_refused"
            nvr._block(key)
        elif isinstance(e, recorders.RecorderError):
            status = "unreachable"
        else:
            status, text = "error", f"The scan failed ({type(e).__name__})."
        _mark(db, d, remaining, status, text, now)
        log.warning("recording scan of %s stopped: %s", d.name, status)
        return {**summary, "failed": status}

    offset = None
    try:
        offset = int((adapter.clock() - now).total_seconds())
    except recorders.Unsupported:
        pass  # a recorder that does not report its clock is not an error
    except Exception as e:  # noqa: BLE001
        return fail(e, live)
    today = local_today(now)
    first = True
    for ch in live:
        st = _state(db, d, ch)
        for day in plan_days(st if st.covered_from or st.last_ok_at else None, today, now):
            if not first and wait is not None and wait(settings.recording_scan_gap_s):
                return {**summary, "stopped": True}
            first = False
            s0, s1 = day_bounds(day)
            try:
                out = adapter.search_checked(ch, s0, s1)
            except recorders.NoCamera as e:  # nothing is connected on THIS channel: say so, and carry on with the other channels
                _mark(db, d, [ch], "channel_empty", str(e), now)
                break
            except Exception as e:  # noqa: BLE001
                return fail(e, [c for c in live if c >= ch])
            replace_day(db, d, ch, day, out.recs, now)
            partial = {x for x in st.partial_days.split(",") if x}
            partial.add(day.isoformat()) if out.truncated else partial.discard(day.isoformat())
            st.partial_days = ",".join(sorted(partial))[:400]
            st.covered_from = s0 if st.covered_from is None else min(st.covered_from, s0)
            st.covered_to = now if day == today else (st.covered_to or now)
            st.status, st.message, st.last_scan_at, st.last_ok_at, st.clock_offset_s = "ok", "", now, now, offset
            db.commit()
            summary["days"] += 1
    return summary


# ---------------------------------------------------------------- the background thread
class RateLimited(Exception):
    def __init__(self, wait_s: float):
        super().__init__(f"A refresh was requested a moment ago. Try again in {round(wait_s)} seconds.")
        self.wait_s = wait_s


class Scanner:
    """One thread, one recorder at a time. Requests are de-duplicated; the periodic tick queues every recorder whose switch is on."""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._pending: set = set()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_manual: dict[int, float] = {}
        self.running: set[tuple[int, Optional[int]]] = set()
        self.errors = 0

    def start(self) -> None:
        if not settings.recording_scan_enabled or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="recording-scan")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def request(self, nvr_id: int, channel: Optional[int] = None) -> bool:
        key = (nvr_id, channel)
        if key in self._pending:
            return False
        self._pending.add(key)
        self._q.put(key)
        return True

    def manual(self, nvr_id: int, channel: Optional[int] = None) -> None:
        """The Refresh button: accepted at most once per RECORDING_MANUAL_SCAN_GAP_S per recorder, so repeated clicks cannot load the recorder."""
        now = time.monotonic()
        wait = self._last_manual.get(nvr_id, 0) + settings.recording_manual_scan_gap_s - now
        if wait > 0:
            raise RateLimited(wait)
        self._last_manual[nvr_id] = now
        self.request(nvr_id, channel)

    def is_scanning(self, nvr_id: int, channel: int) -> bool:
        return any(k[0] == nvr_id and k[1] in (None, channel) for k in self.running)

    def _due(self) -> list[int]:
        with dbm.session_factory(system=True) as s:
            return [r[0] for r in s.execute(select(NvrDevice.id).where(NvrDevice.scan_enabled.is_(True), NvrDevice.enabled.is_(True))).all()]

    def _run(self, nvr_id: int, channel: Optional[int]) -> None:
        with dbm.session_factory(system=True) as s:
            d0 = s.get(NvrDevice, nvr_id)
            org = d0.organization_id if d0 else None
            ok = bool(d0 and d0.scan_enabled and d0.enabled)
        if not ok:
            return
        self.running.add((nvr_id, channel))
        try:
            with dbm.session_factory(org_id=org) as db:
                d = db.get(NvrDevice, nvr_id)
                if d:
                    run_scan(db, d, channel, wait=self._stop.wait)
        except Exception:  # noqa: BLE001 - one bad recorder must never stop the scanner
            self.errors += 1
            log.exception("recording scan crashed for recorder %s", nvr_id)
        finally:
            self.running.discard((nvr_id, channel))

    def _loop(self) -> None:
        next_tick = 0.0
        while not self._stop.is_set():
            try:
                key = self._q.get(timeout=1)
            except queue.Empty:
                key = None
            if key is not None:
                self._pending.discard(key)
                self._run(*key)
                continue
            if time.monotonic() >= next_tick:
                next_tick = time.monotonic() + max(5.0, settings.recording_scan_interval_s)
                try:
                    for nid in self._due():
                        self.request(nid)
                except Exception:  # noqa: BLE001
                    log.exception("recording scan could not list recorders")


scanner = Scanner()
