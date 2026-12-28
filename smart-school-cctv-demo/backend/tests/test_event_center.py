"""Event Center numbers: every figure is counted from the alerts table, in the display time zone, for the caller's organization only."""
from datetime import datetime, timedelta

from sqlalchemy import select

from app import db as dbm, eventcenter
from app.config import settings
from app.db import Alert, Camera, Event
from test_tenant_isolation import client_b, tenants  # noqa: F401

NOW = datetime(2026, 10, 30, 12, 0, 0)   # 15:00 in Mogadishu (UTC+3)


def add(s, cam, kind, status, created):
    ev = Event(ts=created, camera_id=cam.id, observed_branch_id=cam.branch_id, outcome="cross_branch", input_source="live")
    s.add(ev)
    s.flush()
    s.add(Alert(event_id=ev.id, kind=kind, status=status, created_at=created))


def seed():
    with dbm.session_factory(org_id=settings.default_org_id) as s:
        for old in s.scalars(select(Alert)):   # the seeded sample history is not part of what is being counted here
            s.delete(old)
        s.flush()
        cams = {c.code: c for c in s.scalars(select(Camera))}
        a, b = cams["CAM-01"], cams["CAM-02"]
        add(s, a, "cross_branch", "pending", NOW - timedelta(hours=2))
        add(s, a, "cross_branch", "pending", NOW - timedelta(days=1, hours=1))
        add(s, a, "rule_match", "acknowledged", NOW - timedelta(days=1))
        add(s, b, "cross_branch", "dismissed", NOW - timedelta(days=2))
        add(s, b, "unrecognized", "pending", NOW - timedelta(days=3))
        add(s, b, "cross_branch", "pending", NOW - timedelta(days=40))   # outside the window, but still waiting
        s.commit()


def test_counts_rate_trend_and_cameras_come_from_the_alerts(client):
    seed()
    with dbm.session_factory(org_id=settings.default_org_id) as s:
        r = eventcenter.summary(s, days=7, now=NOW)
    assert r["pending_total"] == 4, "all pending, whatever their age"
    assert r["pending_by_kind"] == {"cross_branch": 3, "unrecognized": 1}
    assert r["window_total"] == 5 and r["window_processed"] == 2 and r["processing_rate"] == 40.0
    assert r["by_kind"]["cross_branch"] == {"total": 3, "processed": 1, "pending": 2}
    assert r["by_kind"]["rule_match"]["processed"] == 1
    days = [t["date"] for t in r["trend"]]
    assert len(days) == 7 and days[-1] == "2026-10-30" and days == sorted(days)
    assert sum(sum(v for k, v in t.items() if k != "date") for t in r["trend"]) == 5
    assert r["trend"][-1]["cross_branch"] == 1
    assert [(c["code"], c["pending"]) for c in r["top_cameras"]] == [("CAM-02", 2), ("CAM-01", 2)] or [(c["code"], c["pending"]) for c in r["top_cameras"]] == [("CAM-01", 2), ("CAM-02", 2)]
    assert r["oldest_pending_hours"] == 40 * 24 and r["oldest_pending_at"].endswith("Z")


def test_the_day_boundary_follows_the_display_time_zone(client, monkeypatch):
    monkeypatch.setattr(settings, "display_timezone", "Africa/Mogadishu")
    with dbm.session_factory(org_id=settings.default_org_id) as s:
        cam = s.scalar(select(Camera))
        add(s, cam, "cross_branch", "pending", datetime(2026, 10, 29, 22, 0, 0))   # 01:00 on the 30th in Mogadishu
        s.commit()
        r = eventcenter.summary(s, days=2, now=NOW)
    by_day = {t["date"]: t["cross_branch"] for t in r["trend"]}
    assert by_day == {"2026-10-29": 0, "2026-10-30": 1}


def test_an_empty_installation_shows_zeros_and_no_rate(client):
    with dbm.session_factory(org_id=settings.default_org_id) as s:
        for a in s.scalars(select(Alert)):
            s.delete(a)
        s.commit()
        r = eventcenter.summary(s, days=7, now=NOW)
    assert r["pending_total"] == 0 and r["processing_rate"] is None and r["top_cameras"] == [] and r["oldest_pending_at"] is None


def test_the_route_needs_a_login_and_limits_the_window(client):
    from fastapi.testclient import TestClient
    from app.main import app
    assert TestClient(app).get("/api/event-center").status_code in (401, 403)
    r = client.get("/api/event-center?days=999")
    assert r.status_code == 200 and r.json()["days"] == 30 and len(r.json()["trend"]) == 30
    assert client.get("/api/event-center?days=0").json()["days"] == 1


def test_other_organizations_alerts_are_never_counted(client, client_b, tenants):  # noqa: F811
    b = client_b.get("/api/event-center").json()
    a = client.get("/api/event-center").json()
    assert b["pending_total"] == 1 and [c["code"] for c in b["top_cameras"]] == ["B-CAM-1"]
    assert "B-CAM-1" not in str(a), "organization 1 never sees organization 2's camera or counts"
