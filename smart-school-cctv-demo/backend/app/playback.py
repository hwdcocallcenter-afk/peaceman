"""Recorder playback service: search, calendar, storage and clip export for a registered recorder, through the vendor adapter.

Browser downloads are not recorder recordings: this module only ever reads what the RECORDER stored, and an export is a copy of that footage kept
with who/when/hash. A clip is stored in the investigation folder under a random name (never a user-supplied one).
"""
import hashlib
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, crypto, playback_stream, recorders, recording_scan, videostore
from .db import NvrDevice, RecordingExport, utcnow


def parse_utc(text: str) -> datetime:
    """ISO text -> naive UTC. A value without a zone is taken as UTC (the API always speaks UTC), never as the server's local time."""
    try:
        d = datetime.fromisoformat((text or "").strip().replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "Use a date and time like 2026-10-31T08:00:00Z.") from None
    if d.tzinfo is not None:
        d = d.astimezone(recorders.timezone.utc).replace(tzinfo=None)
    return d


def adapter(d: NvrDevice) -> recorders.Adapter:
    if not d.enabled:
        raise HTTPException(409, f"{d.name} is disconnected. Connect it first.")
    try:
        return recorders.adapter_for(d.vendor, d.host, d.http_port, d.username, crypto.decrypt_text(d.password_enc))
    except recorders.Unsupported as e:
        raise HTTPException(501, str(e)) from None


def _channel(d: NvrDevice, channel: int) -> int:
    if channel < 1 or (d.channel_count and channel > d.channel_count):
        raise HTTPException(422, f"{d.name} has no channel {channel}." if d.channel_count else "Channel numbers start at 1.")
    return channel


def _call(fn, *a):
    """Run an adapter call and turn its two kinds of failure into clear HTTP answers (501 = the recorder cannot, 502 = it was asked and failed)."""
    try:
        return fn(*a)
    except recorders.Unsupported as e:
        raise HTTPException(501, str(e)) from None
    except recorders.NoCamera as e:
        raise HTTPException(409, str(e)) from None  # the recorder answered: this channel simply has no camera
    except recorders.RecorderError as e:
        raise HTTPException(502, str(e)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


def capabilities(d: NvrDevice) -> dict:
    return {"recorder": d.name, "vendor": d.vendor, "recorder_timezone": str(recorders.zone()), "capabilities": adapter(d).capabilities(),
            "note": "verified_on_hardware is false until the feature has been run against a real recorder of this type."}


def _require(d: NvrDevice, a: recorders.Adapter, feature: str) -> None:
    c = a.capabilities().get(feature)
    if not c or not c["supported"]:
        raise HTTPException(501, f"{d.name} ({d.vendor}) does not support this: {c['note'] if c else feature}")


def _as_of(db: Optional[Session], d: NvrDevice, channel: int) -> dict:
    return recording_scan.channel_status(db, d, channel, recording_scan.scanner.is_scanning(d.id, channel)) if db is not None else {}


def search(d: NvrDevice, channel: int, start: datetime, end: datetime, db: Optional[Session] = None) -> dict:
    """Recorded stretches of one channel. From the index (no request to the recorder) when automatic discovery covers this period; otherwise one live search."""
    _channel(d, channel)
    truncated = False
    st = recording_scan.covers(db, d, channel, start) if db is not None else None
    if st is not None:
        recs, source = recording_scan.read_periods(db, d, channel, start, end), "index"
    else:
        a = adapter(d)
        _require(d, a, "search")
        out = _call(a.search_checked, channel, start, end)
        recs, source, truncated = out.recs, "recorder", out.truncated
    periods = recorders.merge(recs)
    note = "" if periods else "The recorder reports no recording in this period."
    if truncated:
        note = (note + " " if note else "") + "The recorder has more recordings than could be listed: this list may be incomplete."
    return {"recorder": d.name, "channel": channel, "start": start.isoformat() + "Z", "end": end.isoformat() + "Z",
            "recorder_timezone": str(recorders.zone()), "periods": [p.d() for p in periods], "count": len(periods),
            "covered_seconds": int(sum((p.end - p.start).total_seconds() for p in periods)), "note": note, "source": source, "truncated": truncated,
            "index": _as_of(db, d, channel) if source == "index" else None}


def calendar(d: NvrDevice, channel: int, year: int, month: int, db: Optional[Session] = None) -> dict:
    """Days with recordings. From the index when automatic discovery covers the whole month (no request to the recorder); otherwise one live search."""
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise HTTPException(422, "Choose a valid month.")
    _channel(d, channel)
    # the month in the RECORDER's calendar, converted to UTC for the query
    first_local = datetime(year, month, 1)
    nxt = datetime(year + (month == 12), month % 12 + 1, 1)
    first_utc, end_utc = recorders.from_local(first_local), recorders.from_local(nxt)
    st = recording_scan.indexed(db, d, channel) if db is not None else None
    if st is not None and st.covered_from <= first_utc:  # the whole month is in the index: no request to the recorder
        return {"recorder": d.name, "channel": channel, "year": year, "month": month, "days": recording_scan.read_days(db, d, channel, year, month),
                "recorder_timezone": str(recorders.zone()), "source": "index", "truncated": False, "index": _as_of(db, d, channel)}
    a = adapter(d)
    _require(d, a, "calendar")
    if st is not None and st.covered_from < end_utc:  # part of the month is indexed: ask the recorder only for the days before the index starts
        out = _call(a.search_checked, channel, first_utc, st.covered_from)
        live = [x for x in recorders.calendar_days(out.recs) if x.startswith(f"{year:04d}-{month:02d}")]
        days = sorted(set(live) | set(recording_scan.read_days(db, d, channel, year, month)))
        return {"recorder": d.name, "channel": channel, "year": year, "month": month, "days": days, "recorder_timezone": str(recorders.zone()),
                "source": "index+recorder", "truncated": out.truncated, "index": _as_of(db, d, channel)}
    out = _call(a.search_checked, channel, first_utc, end_utc)
    days = [x for x in recorders.calendar_days(out.recs) if x.startswith(f"{year:04d}-{month:02d}")]
    return {"recorder": d.name, "channel": channel, "year": year, "month": month, "days": days, "recorder_timezone": str(recorders.zone()),
            "source": "recorder", "truncated": out.truncated, "index": None}


def storage(d: NvrDevice) -> dict:
    a = adapter(d)
    _require(d, a, "storage")
    s = _call(a.storage)
    s["used_percent"] = round(100 * s["used_bytes"] / s["total_bytes"], 1) if s["total_bytes"] else None
    return {"recorder": d.name, **s, "note": "Capacity as reported by the recorder. Retention (how many days it keeps) is not reported by this API; it depends on the recorder's schedule and disk size."}


CAPACITY_WARN, CAPACITY_CRITICAL = 85.0, 95.0
STORAGE_SUMMARY_TTL_S = 600  # the Dashboard asks every 30 s; a recorder is asked at most this often, and a failed ask is not repeated sooner
_summary_cache: dict[int, tuple[float, dict]] = {}


def storage_summary(db: Session) -> list[dict]:
    """Disk capacity of every ONLINE recorder (live status, recorder_monitor) for the Dashboard. A recorder that is disabled or not known to be online is not contacted at all (no login
    attempts against a recorder that already refused or cannot be reached), and each recorder is read at most once per STORAGE_SUMMARY_TTL_S."""
    import time
    now, out = time.time(), []
    for d in db.scalars(select(NvrDevice).order_by(NvrDevice.id)):
        from . import nvr  # imported here: nvr imports live and camerasetup, which playback does not need at import time
        live = nvr.live_status(d)
        row: dict = {"id": d.id, "name": d.name, "status": live["status"], "connection": live["connection"], "storage": None, "error": None, "as_of": None}
        if d.enabled and live["connection"]["state"] == "online":  # only a recorder confirmed reachable just now is asked; a stored "online" is not enough
            hit = _summary_cache.get(d.id)
            if hit and now - hit[0] < STORAGE_SUMMARY_TTL_S:
                row.update(hit[1])
            else:
                got: dict = {}
                try:
                    s = storage(d)
                    pct = s["used_percent"]
                    s["level"] = "unknown" if pct is None else "critical" if pct >= CAPACITY_CRITICAL else "warning" if pct >= CAPACITY_WARN else "ok"
                    got = {"storage": s, "error": None}
                except HTTPException as e:
                    got = {"storage": None, "error": str(e.detail)}
                except Exception as e:  # noqa: BLE001 - the Dashboard must keep working whatever the recorder does
                    got = {"storage": None, "error": f"The recorder could not be read ({type(e).__name__})."}
                got["as_of"] = now
                _summary_cache[d.id] = (now, got)
                row.update(got)
        out.append(row)
    return out


def recording_status(db: Session, d: NvrDevice) -> dict:
    """Recording management for one recorder: the disks (with a warning level), each channel's schedule and what the index says is available. Every part
    reports its own failure, so a recorder that cannot report its schedule still shows its storage. Schedules are read only: nothing is changed on the recorder."""
    out: dict = {"recorder": d.name, "recorder_timezone": str(recorders.zone()), "storage": None, "schedules": [], "retention": [], "scan_enabled": bool(d.scan_enabled)}
    chans = [c for c, _s in recording_scan.scan_channels(db, d)]
    from . import nvr  # imported here (see storage_summary)
    live = nvr.live_status(d)
    out["connection"] = live["connection"]
    a = None
    if live["connection"]["state"] != "online":
        # The live status (recorder_monitor) does not confirm the recorder is reachable right now: the disks and schedules are NOT requested, so an
        # unreachable or refusing recorder is never asked. Each part says why it is empty; the index below is local data and is still shown.
        word = {"unreachable": "unreachable", "offline": "offline (" + str(live["status"]).replace("_", " ") + ")", "unknown": "not confirmed online yet",
                "disabled": "disconnected by an administrator"}.get(live["connection"]["state"], live["connection"]["state"])
        why = f"Not requested: the recorder is {word}. {live['connection']['message']}".strip()
        out["storage"] = {"error": why, "skipped": True}
        out["schedules"] = [{"channel": c, "error": why, "skipped": True} for c in chans]
    else:
        try:
            a = adapter(d)
        except HTTPException as e:
            out["storage"] = {"error": str(e.detail)}
            out["schedules"] = [{"channel": c, "error": str(e.detail)} for c in chans]
    if a is not None:
        try:
            s = storage(d)
            pct = s["used_percent"]
            s["level"] = "unknown" if pct is None else "critical" if pct >= CAPACITY_CRITICAL else "warning" if pct >= CAPACITY_WARN else "ok"
            out["storage"] = s
        except HTTPException as e:
            out["storage"] = {"error": str(e.detail), "status_code": e.status_code}
        if chans:
            if not a.capabilities().get("recording_schedule", {}).get("supported"):
                out["schedules"] = [{"channel": c, "error": "This recorder type does not report recording schedules."} for c in chans]
            else:
                try:
                    got = a.schedules(chans)
                    out["schedules"] = [({"channel": c, "error": str(v)} if isinstance(v, Exception) else v) for c, v in got.items()]
                except recorders.Unsupported as e:
                    out["schedules"] = [{"channel": c, "error": str(e)} for c in chans]
                except recorders.RecorderError as e:
                    out["schedules"] = [{"channel": c, "error": str(e)} for c in chans]
    from sqlalchemy import func
    from .db import RecordingIndex
    for c in chans:
        r = db.execute(select(func.min(RecordingIndex.start_at), func.max(RecordingIndex.end_at), func.count(func.distinct(RecordingIndex.day)))
                       .where(RecordingIndex.nvr_id == d.id, RecordingIndex.channel == c)).one()
        out["retention"].append({"channel": c, "oldest": r[0].isoformat() + "Z" if r[0] else None, "newest": r[1].isoformat() + "Z" if r[1] else None,
                                 "days_with_recordings": r[2] or 0, "index": recording_scan.channel_status(db, d, c, recording_scan.scanner.is_scanning(d.id, c))})
    out["note"] = ("Availability is counted from the recorder's recording list (automatic recording discovery), not from the recorder's configured retention. "
                   "Nothing here has been verified on a real recorder yet.")
    return out


def start_playback(db: Session, d: NvrDevice, channels: list[int], start: datetime, speed: float, actor: str) -> dict:
    """Open one player per channel, all at `start`. The recorder's login is added inside the server; the browser only ever sees picture URLs."""
    a = adapter(d)
    _require(d, a, "browser_playback")
    pw = crypto.decrypt_text(d.password_enc)
    names = {c.get("channel"): c.get("title") for c in __import__("json").loads(d.channels_json or "[]")}
    entries = []
    for ch in channels:
        _channel(d, ch)

        def build(s, e, ch=ch):
            base = a.playback_url(ch, s, e, d.port)
            if not base:
                raise recorders.Unsupported("This recorder type cannot play recordings yet.")
            return playback_stream.with_login(base, d.username, pw)
        entries.append({"channel": ch, "label": f"{d.name} ch{ch}" + (f" {names[ch]}" if names.get(ch) else ""), "build_url": build, "secrets": (pw,)})
    try:
        gid = playback_stream.manager.create(db.info.get("org_id") or 0, actor, entries, start, speed)
    except playback_stream.PlaybackError as e:
        raise HTTPException(409 if "At most" in str(e) else 422, str(e)) from None
    return {**playback_stream.manager.status(gid, db.info.get("org_id") or 0), "recorder_timezone": str(recorders.zone()),
            "note": "Playback is served picture by picture from the recorder's own recording. Not yet verified on a real recorder."}


def export_dir(org_id: int) -> Path:
    p = videostore.org_dir(org_id) / "exports"
    p.mkdir(exist_ok=True)
    return p


def export_d(x: RecordingExport) -> dict:
    return {"id": x.id, "recorder": x.nvr_name, "nvr_id": x.nvr_id, "channel": x.channel, "start": x.start_at.isoformat() + "Z", "end": x.end_at.isoformat() + "Z",
            "requested_by": x.requested_by, "created_at": x.created_at.isoformat() + "Z", "status": x.status, "message": x.message,
            "size_bytes": x.size_bytes, "sha256": x.sha256, "extension": x.extension, "browser_playable": x.browser_playable,
            "downloadable": x.status == "done" and bool(x.stored_name)}


def export_clip(db: Session, d: NvrDevice, channel: int, start: datetime, end: datetime, actor: str) -> dict:
    a = adapter(d)
    _require(d, a, "export")
    org = db.info.get("org_id") or 0
    name = os.urandom(16).hex()
    row = RecordingExport(nvr_id=d.id, nvr_name=d.name, channel=_channel(d, channel), start_at=start, end_at=end, requested_by=actor)
    try:
        ex = _call(a.export, channel, start, end, export_dir(org), name)
    except HTTPException as e:
        row.status, row.message = "failed", str(e.detail)[:300]
        db.add(row)
        db.commit()
        audit.log(db, actor, "admin", f"recording export failed {d.name} ch{channel}", e.status_code, row.message)
        raise
    row.stored_name, row.extension, row.size_bytes, row.sha256, row.browser_playable = ex.path.name, ex.extension, ex.size, ex.sha256, ex.browser_playable
    db.add(row)
    db.commit()
    audit.log(db, actor, "admin", f"recording export {d.name} ch{channel}", 200,
              f"{start.isoformat()}Z..{end.isoformat()}Z sha256={ex.sha256[:16]} size={ex.size} (credentials are never recorded)")
    return export_d(row)


def exports(db: Session, limit: int = 100) -> list[dict]:
    return [export_d(x) for x in db.scalars(select(RecordingExport).order_by(RecordingExport.id.desc()).limit(min(max(limit, 1), 500)))]


def file_for(db: Session, export_id: int) -> tuple[RecordingExport, Path]:
    x = db.get(RecordingExport, export_id)
    if x is None or x.status != "done" or not x.stored_name:
        raise HTTPException(404, "No such exported clip.")
    org = db.info.get("org_id") or 0
    p = export_dir(org) / x.stored_name
    if p.name != x.stored_name or not p.is_file():  # the name is ours; the check keeps it inside the folder
        raise HTTPException(410, "The exported file is no longer on this computer.")
    return x, p


def verify(x: RecordingExport, p: Path) -> bool:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest() == x.sha256
