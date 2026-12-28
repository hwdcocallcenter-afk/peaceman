"""Event Center numbers (the SmartPSS Event Center idea): how many alarms are still unprocessed, how fast they are being handled, the last days
as a trend, and which cameras produce the most. Read-only: every number is counted from the alerts table of the caller's organization.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .db import Alert, Camera, Event, utcnow

KINDS = ("cross_branch", "rule_match", "unrecognized", "recognition")
PENDING = "pending"


def _zone() -> ZoneInfo:
    try:
        return ZoneInfo(settings.display_timezone)
    except Exception:  # noqa: BLE001 - an unknown zone name must not break the page
        return ZoneInfo("UTC")


def summary(db: Session, days: int = 7, branch_id: Optional[int] = None, now: Optional[datetime] = None) -> dict:
    """`now` is injectable for tests (naive UTC). Samples (seeded history) are counted like any other alert; each row says where it came from."""
    days = min(max(int(days), 1), 30)
    z = _zone()
    now = now or utcnow()
    local_now = now.replace(tzinfo=timezone.utc).astimezone(z)
    first_day = (local_now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_utc = first_day.astimezone(timezone.utc).replace(tzinfo=None)

    def scoped(sel):
        sel = sel.join(Event, Event.id == Alert.event_id)
        return sel.where(Event.observed_branch_id == branch_id) if branch_id else sel

    # everything still waiting, whatever its age
    pending_by_kind = dict(db.execute(scoped(select(Alert.kind, func.count(Alert.id))).where(Alert.status == PENDING).group_by(Alert.kind)).all())
    pending_total = sum(pending_by_kind.values())
    oldest = db.scalar(scoped(select(func.min(Alert.created_at))).where(Alert.status == PENDING))
    # the window
    rows = db.execute(scoped(select(Alert.kind, Alert.status, Alert.created_at)).where(Alert.created_at >= start_utc)).all()
    by_kind = {k: {"total": 0, "processed": 0, "pending": 0} for k in KINDS}
    trend: dict[str, dict[str, int]] = {}
    for i in range(days):
        trend[(first_day + timedelta(days=i)).strftime("%Y-%m-%d")] = {k: 0 for k in KINDS}
    total = processed = 0
    for kind, status, created in rows:
        k = kind if kind in by_kind else "recognition"
        by_kind[k]["total"] += 1
        done = status != PENDING
        by_kind[k]["processed" if done else "pending"] += 1
        total += 1
        processed += 1 if done else 0
        day = created.replace(tzinfo=timezone.utc).astimezone(z).strftime("%Y-%m-%d")
        if day in trend:
            trend[day][k] += 1
    cams = db.execute(scoped(select(Camera.code, Camera.name, func.count(Alert.id))).join(Camera, Camera.id == Event.camera_id)
                      .where(Alert.status == PENDING).group_by(Camera.id).order_by(func.count(Alert.id).desc()).limit(5)).all()
    return {
        "days": days, "timezone": str(z), "window_total": total, "window_processed": processed,
        "processing_rate": round(100 * processed / total, 1) if total else None,
        "pending_total": pending_total, "pending_by_kind": pending_by_kind,
        "oldest_pending_at": oldest.isoformat() + "Z" if oldest else None,
        "oldest_pending_hours": round((now - oldest).total_seconds() / 3600, 1) if oldest else None,
        "by_kind": by_kind, "trend": [{"date": d, **v} for d, v in trend.items()],
        "top_cameras": [{"code": c, "name": n, "pending": p} for c, n, p in cams],
    }
