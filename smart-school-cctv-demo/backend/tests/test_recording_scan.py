"""Automatic recording discovery (R-01): the index, the scanner, the states, the request budget and the routes.

HARDWARE: none. The 'recorder' is a mock adapter that returns scripted recordings and counts how often it is asked. Passing proves the software logic; it says
nothing about whether a real Dahua recorder answers the way the adapter expects. Real-recorder acceptance tests are listed in docs/ENTERPRISE_ROADMAP.md (3.8 B).
"""
import json
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db as dbm
from app import nvr, recorder_monitor, recorders, recording_scan
from app.config import settings
from app.db import AuditLog, NvrDevice, RecordingIndex, RecordingScanState
from app.main import app
from app.recorders_mock import MockAdapter
from test_live import wait_for
from test_recorder_playback import dt, rec  # noqa: F401
from test_tenant_isolation import client_b, tenants  # noqa: F401

NOW = datetime(2026, 11, 1, 10, 0, 0)    # 13:00 on the recorder's clock (UTC+3): today is 2026-11-01
PW = "pw-test-1"


@pytest.fixture
def env(client, rec, monkeypatch):  # noqa: F811
    recording_scan.scanner.stop()  # the tests drive the scan themselves; the background thread must not run its own scan beside them and change what they count
    monkeypatch.setattr(settings, "recording_scan_gap_s", 0)
    monkeypatch.setattr(settings, "recording_backfill_days", 3)
    monkeypatch.setattr(settings, "recording_manual_scan_gap_s", 30)
    monkeypatch.setattr(nvr, "_blocked", {})
    monkeypatch.setattr(recording_scan, "utcnow", lambda: NOW + timedelta(minutes=1))  # the tests live at a fixed moment: the real clock must not make an index "stale"
    MockAdapter.recordings = {1: [(dt("2026-10-30T06:00:00"), dt("2026-10-30T08:00:00"), "continuous"),
                                  (dt("2026-10-30T21:30:00"), dt("2026-10-31T00:10:00"), "continuous"),   # 00:30-03:10 on the 31st, local
                                  (dt("2026-10-31T05:00:00"), dt("2026-10-31T09:00:00"), "motion"),
                                  (dt("2026-11-01T05:00:00"), dt("2026-11-01T09:00:00"), "continuous")]}
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.scalar(select(NvrDevice))
        d.channel_count = 3
        d.channels_json = json.dumps([{"channel": 1, "title": "Gate", "state": "online"}, {"channel": 2, "title": "Hall", "state": "online"},
                                      {"channel": 3, "title": "", "state": "empty"}])
        d.scan_enabled = True
        db.commit()
    MockAdapter.calls = []
    yield client, rec
    recording_scan.scanner.stop()


def scan(now=NOW, channel=None, wait=None):
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        return recording_scan.run_scan(db, db.scalar(select(NvrDevice)), channel, wait, now)


def rows(channel=1):
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        return [(r.day, r.start_at, r.end_at, r.kind) for r in db.scalars(select(RecordingIndex).where(RecordingIndex.channel == channel).order_by(RecordingIndex.start_at))]


def state(channel=1):
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        return recording_scan.channel_status(db, db.scalar(select(NvrDevice)), channel)


def searches():
    return [c for c in MockAdapter.calls if c[0] == "search"]


# ---------------------------------------------------------------- the first scan, and reading it without asking the recorder
def test_the_first_scan_fills_the_index_and_playback_then_reads_it_without_asking_the_recorder(env):
    c, rid = env
    r = scan()
    assert r["failed"] is None and r["stopped"] is False and r["days"] == 6, "3 days x 2 channels with a camera (channel 3 is empty)"
    assert [(d, k) for d, _s, _e, k in rows(1)] == [("2026-10-30", "continuous"), ("2026-10-31", "continuous"), ("2026-10-31", "motion"), ("2026-11-01", "continuous")]
    assert rows(2) == [], "a channel with nothing recorded has no rows, and is still marked as scanned"
    before = len(searches())
    cal11 = c.get(f"/api/nvr/devices/{rid}/calendar?channel=1&year=2026&month=11").json()
    assert cal11["days"] == ["2026-11-01"] and cal11["source"] == "index" and cal11["index"]["status"] == "ok"
    assert len(searches()) == before, "a month inside the index makes no request to the recorder"
    cal10 = c.get(f"/api/nvr/devices/{rid}/calendar?channel=1&year=2026&month=10").json()
    assert cal10["source"] == "index+recorder" and cal10["days"] == ["2026-10-30", "2026-10-31"]
    assert len(searches()) == before + 1, "a month the index only partly reaches asks the recorder once, only for the days before the index starts"
    before = len(searches())
    s = c.get(f"/api/nvr/devices/{rid}/recordings?channel=1&start=2026-10-30T21:00:00Z&end=2026-10-31T21:00:00Z").json()
    assert s["source"] == "index" and [(p["kind"], p["start"]) for p in s["periods"]] == [("continuous", "2026-10-30T21:30:00Z"), ("motion", "2026-10-31T05:00:00Z")]
    assert len(searches()) == before, "the timeline made no request to the recorder"
    older = c.get(f"/api/nvr/devices/{rid}/calendar?channel=1&year=2026&month=9").json()
    assert older["source"] == "recorder", "a month the index does not reach is read from the recorder, never guessed"


def test_a_stretch_over_midnight_is_cut_at_midnight_so_each_day_can_be_replaced_alone(env):
    MockAdapter.recordings = {1: [(dt("2026-10-31T20:00:00"), dt("2026-10-31T22:00:00"), "continuous")]}   # 23:00 to 01:00 local
    scan()
    assert [(d, s.isoformat(), e.isoformat()) for d, s, e, _k in rows(1)] == [("2026-10-31", "2026-10-31T20:00:00", "2026-10-31T21:00:00"),
                                                                              ("2026-11-01", "2026-10-31T21:00:00", "2026-10-31T22:00:00")]


def test_later_scans_read_only_what_can_have_changed(env):
    scan()
    MockAdapter.calls = []
    scan(NOW + timedelta(minutes=10))
    assert searches() == [("search", 1), ("search", 2)], "same day: only today, once per channel (no older day, no empty channel)"
    MockAdapter.calls = []
    scan(datetime(2026, 11, 1, 21, 30, 0))       # 00:30 on the 2nd: yesterday's last read, plus one older day re-checked
    assert len(searches()) == 6 and set(searches()) == {("search", 1), ("search", 2)}
    MockAdapter.calls = []
    scan(datetime(2026, 11, 1, 21, 40, 0))
    assert len(searches()) == 2, "and back to today only"


def test_a_scan_replaces_the_day_so_a_recording_the_recorder_no_longer_has_disappears(env):
    scan()
    assert len(rows(1)) == 4
    MockAdapter.recordings[1] = [x for x in MockAdapter.recordings[1] if x[0] != dt("2026-11-01T05:00:00")]
    scan(NOW + timedelta(minutes=10))
    assert [d for d, *_ in rows(1)] == ["2026-10-30", "2026-10-31", "2026-10-31"]
    MockAdapter.recordings[1].append((dt("2026-11-01T09:30:00"), dt("2026-11-01T09:50:00"), "alarm"))   # a new recording appears
    scan(NOW + timedelta(minutes=20))
    assert [k for d, _s, _e, k in rows(1) if d == "2026-11-01"] == ["alarm"]


# ---------------------------------------------------------------- never silent about what it could not list
def test_a_listing_that_hits_the_recorders_cap_is_split_into_hours_and_only_reported_partial_if_still_capped():
    full = [recorders.Recording(1, dt("2026-11-01T00:00:00") + timedelta(minutes=10 * i), dt("2026-11-01T00:00:00") + timedelta(minutes=10 * i + 10)) for i in range(24 * 6)]

    class Capped(recorders.DahuaAdapter):
        calls = 0

        def _search_once(self, channel, start, end):
            type(self).calls += 1
            inside = [r for r in full if r.end > start and r.start < end]
            return (inside[:100], True) if len(inside) > 100 else (inside, False)
    a = Capped("h", 80, "u", "p")
    out = a.search_checked(1, dt("2026-11-01T00:00:00"), dt("2026-11-02T00:00:00"))
    assert out.truncated is False and len(out.recs) == len(full), "complete after splitting"
    assert Capped.calls > 1

    class Hopeless(recorders.DahuaAdapter):
        def _search_once(self, channel, start, end):
            return full[:5], True
    out = Hopeless("h", 80, "u", "p").search_checked(1, dt("2026-11-01T00:00:00"), dt("2026-11-01T06:00:00"))
    assert out.truncated is True, "still capped at one hour: reported, not hidden"


def test_a_day_that_stays_capped_is_marked_partial_and_the_operator_is_told(env, monkeypatch):
    class Capped(MockAdapter):
        def search_checked(self, channel, start, end):
            return recorders.SearchOutcome(self.search(channel, start, end), truncated=True)
    monkeypatch.setitem(recorders._FACTORIES, "dahua", Capped)
    scan()
    st = state(1)
    assert st["status"] == "partial" and "2026-11-01" in st["partial_days"] and "could not be listed completely" in st["message"]
    monkeypatch.setitem(recorders._FACTORIES, "dahua", MockAdapter)
    scan(NOW + timedelta(minutes=10))
    assert "2026-11-01" not in state(1)["partial_days"] and "2026-10-31" in state(1)["partial_days"], "a day is cleared when it is read completely"


# ---------------------------------------------------------------- the states the operator sees
def test_every_situation_has_its_own_honest_message(env, monkeypatch):
    c, rid = env
    with dbm.session_factory(org_id=settings.default_org_id) as db:   # never scanned
        d = db.scalar(select(NvrDevice))
        assert recording_scan.channel_status(db, d, 1)["status"] == "never_scanned" and "Not scanned yet" in recording_scan.channel_status(db, d, 1)["message"]
    scan()
    assert state(1)["status"] == "ok" and state(3)["status"] == "channel_empty" and "no camera" in state(3)["message"]
    assert state(2)["status"] == "no_recordings", "scanned fine, nothing there: not the same as 'not scanned'"
    assert not any(ch == 3 for _n, ch in searches()), "an empty channel is not asked"
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.scalar(select(NvrDevice))
        assert recording_scan.channel_status(db, d, 3, scanning=True)["status"] == "channel_empty", "and is not shown as being read while the others are"
        assert recording_scan.channel_status(db, d, 1, scanning=True)["status"] == "scanning"
    with dbm.session_factory(org_id=settings.default_org_id) as db:   # stale: the same index, more than three intervals later
        d = db.scalar(select(NvrDevice))
        assert recording_scan.channel_status(db, d, 1, now=NOW + timedelta(minutes=1))["status"] == "ok"
        stale = recording_scan.channel_status(db, d, 1, now=NOW + timedelta(seconds=4 * settings.recording_scan_interval_s))
        assert stale["status"] == "stale" and "not been refreshed" in stale["message"]

    class Down(MockAdapter):
        def search_checked(self, channel, start, end):
            raise recorders.RecorderError("The recorder did not answer (TimeoutError).")
    monkeypatch.setitem(recorders._FACTORIES, "dahua", Down)
    assert scan(NOW + timedelta(minutes=10))["failed"] == "unreachable"
    assert state(1)["status"] == "unreachable" and "did not answer" in state(1)["message"]
    assert len(rows(1)) == 4, "what was known stays available, labelled with when it was true"
    cal = c.get(f"/api/nvr/devices/{rid}/calendar?channel=1&year=2026&month=11").json()
    assert cal["source"] == "index" and cal["index"]["status"] == "unreachable" and cal["days"] == ["2026-11-01"]

    monkeypatch.delitem(recorders._FACTORIES, "dahua")
    assert scan(NOW + timedelta(minutes=20))["failed"] == "unsupported_api"
    assert state(1)["status"] == "unsupported_api" and "not supported" in state(1)["message"]


def test_a_refused_login_stops_the_scan_and_is_not_retried_for_a_while(env):
    MockAdapter.fail_login = True
    assert scan()["failed"] == "login_refused"
    first = len(MockAdapter.calls)
    assert state(1)["status"] == "login_refused"
    assert scan(NOW + timedelta(minutes=1))["failed"] == "login_refused"
    assert len(MockAdapter.calls) == first, "the second attempt never reached the recorder"
    assert "paused" in state(1)["message"]


def test_pauses_between_searches_and_a_stop_leave_an_honest_partial_coverage(env, monkeypatch):
    waits = []

    def wait(s):
        waits.append(s)
        return len(waits) >= 2          # stop after the second pause
    monkeypatch.setattr(settings, "recording_scan_gap_s", 7)
    r = scan(wait=wait)
    assert waits == [7, 7] and r["stopped"] is True and r["days"] == 2
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        st = db.scalar(select(RecordingScanState).where(RecordingScanState.channel == 1))
        assert st.covered_from == recording_scan.day_bounds(datetime(2026, 10, 31).date())[0], "covered back to the oldest day actually read, no further"


def test_a_recorder_with_no_known_channels_says_so_instead_of_inventing_any(env):
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.scalar(select(NvrDevice))
        d.channels_json, d.channel_count = "[]", None
        db.commit()
    r = scan()
    assert r["channels"] == 0 and "discover" in r["failed"] and searches() == []


def test_the_recorder_clock_is_compared_and_a_wrong_one_is_flagged(env):
    MockAdapter.clock_skew_s = 600
    scan(datetime.utcnow())
    st = state(1)
    assert st["clock_warning"] is True and 590 <= st["clock_offset_s"] <= 610


# ---------------------------------------------------------------- the switch, the routes and who may use them
def test_scanning_is_off_by_default_and_a_switched_off_recorder_is_never_read(client, rec):  # noqa: F811
    d = client.get("/api/nvr/devices").json()[0]
    assert d["scan_enabled"] is False
    MockAdapter.calls = []
    assert client.get(f"/api/nvr/devices/{rec}/calendar?channel=1&year=2026&month=11").json()["source"] == "recorder"
    assert client.post(f"/api/nvr/devices/{rec}/scan", json={}).status_code == 409
    assert recording_scan.scanner._due() == []
    st = client.get(f"/api/nvr/devices/{rec}/scan-status").json()
    assert st["scan_enabled"] is False


def test_switching_on_is_audited_and_the_refresh_button_is_rate_limited(env):
    c, rid = env
    assert c.put(f"/api/nvr/devices/{rid}", json={"scan_enabled": False}).json()["scan_enabled"] is False
    assert c.put(f"/api/nvr/devices/{rid}", json={"scan_enabled": True}).json()["scan_enabled"] is True
    log = " ".join(a["action"] + " " + a["detail"] for a in c.get("/api/audit?limit=100").json())
    assert "automatic recording discovery switched on" in log and "metadata only" in log
    assert c.post(f"/api/nvr/devices/{rid}/scan", json={"channel": 1}).status_code == 200
    r = c.post(f"/api/nvr/devices/{rid}/scan", json={})
    assert r.status_code == 429 and "Try again" in r.json()["detail"]
    assert PW not in log


def test_the_background_scanner_scans_a_recorder_that_is_switched_on(env, monkeypatch):
    c, rid = env
    monkeypatch.setattr(settings, "recording_scan_interval_s", 3600)
    sc = recording_scan.Scanner()
    sc.start()
    try:
        assert sc.request(rid) is True and sc.request(rid) is False, "a second request while one is waiting is merged"
        assert wait_for(lambda: state(1)["status"] == "ok" and not sc.running, 30)
        assert len(rows(1)) == 4 and sc.errors == 0
    finally:
        sc.stop()


def test_recording_status_shows_disks_schedules_and_what_is_available_and_reports_each_failure_alone(env, monkeypatch):
    c, rid = env
    scan()
    recorder_monitor.monitor.record(rid, True)  # disks and schedules are only requested from a recorder confirmed reachable right now
    r = c.get(f"/api/nvr/devices/{rid}/recording-status").json()
    assert r["storage"]["level"] == "ok" and r["storage"]["used_percent"] == 25.0
    assert [s["channel"] for s in r["schedules"]] == [1, 2, 3] and r["schedules"][0]["always"] is True and r["schedules"][0]["mode"] == "automatic"
    ret = {x["channel"]: x for x in r["retention"]}
    assert ret[1]["oldest"] == "2026-10-30T06:00:00Z" and ret[1]["days_with_recordings"] == 3 and ret[2]["oldest"] is None
    assert "not verified" in r["note"].lower() or "Nothing here has been verified" in r["note"]
    monkeypatch.setattr(MockAdapter, "used", int(MockAdapter.total * 0.97))  # restored after the test: the mock keeps it on the class
    assert c.get(f"/api/nvr/devices/{rid}/recording-status").json()["storage"]["level"] == "critical"
    MockAdapter.unsupported = {"storage", "recording_schedule"}
    r2 = c.get(f"/api/nvr/devices/{rid}/recording-status").json()
    assert "error" in r2["storage"] and all("error" in s for s in r2["schedules"]) and len(r2["retention"]) == 3, "the index part still answers"


def test_only_administrators_see_it_and_other_organizations_never_do(env, client_b, tenants):  # noqa: F811
    c, rid = env
    scan()
    for path in (f"/api/nvr/devices/{rid}/scan-status", f"/api/nvr/devices/{rid}/recording-status"):
        assert client_b.get(path).status_code == 404
        rev = TestClient(app)
        assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
        assert rev.get(path).status_code == 403
        assert TestClient(app).get(path).status_code in (401, 403)
    h = {"x-csrf-token": TestClient(app).get("/api/auth/me").json().get("csrf_token", "")}
    assert client_b.post(f"/api/nvr/devices/{rid}/scan", json={}).status_code == 404
    assert client_b.get(f"/api/nvr/devices/{rid}/calendar?channel=1&year=2026&month=11").status_code == 404
    with dbm.session_factory(org_id=2) as db:
        assert db.scalars(select(RecordingIndex)).all() == [], "organization 2 sees none of organization 1's index"
    assert h is not None


def test_no_password_appears_in_the_index_the_states_or_any_response(env):
    c, rid = env
    scan()
    texts = [c.get(f"/api/nvr/devices/{rid}/scan-status").text, c.get(f"/api/nvr/devices/{rid}/recording-status").text, c.get("/api/nvr/devices").text]
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        texts.append(" ".join(f"{r.status} {r.message}" for r in db.scalars(select(RecordingScanState))))
        texts.append(" ".join(f"{a.action} {a.detail}" for a in db.scalars(select(AuditLog))))
    assert all(PW not in t for t in texts)


def test_removing_a_recorder_removes_only_its_index_not_the_cameras(env):
    c, rid = env
    scan()
    cams = {x["code"] for x in c.get("/api/cameras").json()}
    assert c.delete(f"/api/nvr/devices/{rid}").status_code == 200
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        assert db.scalars(select(RecordingIndex)).all() == [] and db.scalars(select(RecordingScanState)).all() == []
    assert {x["code"] for x in c.get("/api/cameras").json()} == cams


def test_the_configuration_page_address_has_no_login_is_audited_and_is_for_administrators(env, client_b, tenants):  # noqa: F811
    c, rid = env
    r = c.get(f"/api/nvr/devices/{rid}/configure-url")
    assert r.status_code == 200 and r.json()["url"] == "http://127.0.0.1/" and PW not in r.text and "admin" not in r.json()["url"]
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.scalar(select(NvrDevice))
        assert recording_scan.nvr.configure_url(d) == "http://127.0.0.1/"
        d.http_port = 8080
        assert nvr.configure_url(d) == "http://127.0.0.1:8080/"
        d.http_port = 443
        assert nvr.configure_url(d) == "https://127.0.0.1/"
        db.rollback()
    log = " ".join(a["action"] + " " + a["detail"] for a in c.get("/api/audit?limit=50").json())
    assert "configuration page opened" in log and PW not in log
    assert client_b.get(f"/api/nvr/devices/{rid}/configure-url").status_code == 404
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert rev.get(f"/api/nvr/devices/{rid}/configure-url").status_code == 403
    assert TestClient(app).get(f"/api/nvr/devices/{rid}/configure-url").status_code in (401, 403)


def test_a_channel_with_no_camera_is_marked_empty_and_the_scan_goes_on_with_the_next_channels(env, monkeypatch):
    """Verified on a real recorder: it answers HTTP 400 for a channel with no camera. That must not stop the scan or mark every later channel unreachable."""
    c, rid = env
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.scalar(select(NvrDevice))
        d.channels_json = json.dumps([{"channel": n, "title": "", "state": "unknown"} for n in (1, 2, 3)])
        db.commit()
    MockAdapter.no_camera = {2}
    MockAdapter.recordings = {1: MockAdapter.recordings[1], 3: MockAdapter.recordings[1]}
    out = scan()
    assert out["failed"] is None
    assert state(1)["status"] == "ok" and state(3)["status"] == "ok", "channels on both sides of the empty one were read"
    s2 = state(2)
    assert s2["status"] == "channel_empty" and "no camera on channel 2" in s2["message"]
    assert rows(3), "channel 3 has its recordings listed"
    r = c.get(f"/api/nvr/devices/{rid}/recordings?channel=2&start=2026-11-01T00:00:00Z&end=2026-11-01T06:00:00Z")
    assert r.status_code == 409 and "no camera on channel 2" in r.json()["detail"]
