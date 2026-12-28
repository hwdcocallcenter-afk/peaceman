"""Recorder playback: search, calendar, storage, clip export and the export history.

HARDWARE: none. These tests use (1) a mock adapter and (2) a tiny local HTTP server that imitates Dahua's documented mediaFileFind/storage answers.
Passing proves the software behaves; it does NOT prove any real recorder works. Real-device verification is still to be done.
"""
import hashlib
import http.server
import threading
from datetime import datetime, timedelta

import pytest

from app import recorders
from app.main import app
from app.recorders import Recording, merge, calendar_days
from app.recorders_mock import MockAdapter


def dt(s):
    return datetime.fromisoformat(s)


def z(d):
    return d.isoformat() + "Z"


@pytest.fixture
def rec(client, monkeypatch):
    MockAdapter.reset()
    monkeypatch.setitem(recorders._FACTORIES, "dahua", MockAdapter)
    r = client.post("/api/nvr/devices", json={"name": "Main NVR", "host": "127.0.0.1", "port": 554, "http_port": 80, "username": "admin", "password": "pw-test-1"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def script(ch=1):
    MockAdapter.recordings = {ch: [(dt("2026-10-30T21:30:00"), dt("2026-10-31T00:10:00"), "continuous"), (dt("2026-10-31T08:00:00"), dt("2026-10-31T08:20:00"), "motion")]}


# ---------------------------------------------------------------- pure logic
def test_merge_joins_touching_pieces_only_on_same_channel_and_kind():
    a = dt("2026-10-31T00:00:00")
    items = [Recording(1, a, a + timedelta(minutes=1)), Recording(1, a + timedelta(minutes=1), a + timedelta(minutes=2)),
             Recording(1, a + timedelta(minutes=5), a + timedelta(minutes=6)), Recording(2, a, a + timedelta(minutes=1)),
             Recording(1, a + timedelta(minutes=2), a + timedelta(minutes=3), "motion")]
    out = merge(items)
    assert [(r.channel, r.kind, int((r.end - r.start).total_seconds())) for r in out] == [(1, "continuous", 120), (1, "motion", 60), (1, "continuous", 60), (2, "continuous", 60)]


def test_calendar_days_use_the_recorder_zone_not_utc():
    # 21:30Z is already the next day in Mogadishu (UTC+3)
    days = calendar_days([Recording(1, dt("2026-10-30T21:30:00"), dt("2026-10-30T22:00:00"))])
    assert days == ["2026-10-31"]


def test_a_recording_over_midnight_marks_both_days():
    days = calendar_days([Recording(1, dt("2026-10-30T20:00:00"), dt("2026-10-30T22:00:00"))])  # 23:00 -> 01:00 local
    assert days == ["2026-10-30", "2026-10-31"]


def test_unknown_vendor_is_refused_clearly():
    with pytest.raises(recorders.Unsupported, match="not supported"):
        recorders.adapter_for("acme", "h", 80, "u", "p")


def test_the_mock_is_not_registered_in_the_application():
    assert "mock" not in recorders._FACTORIES and set(recorders._FACTORIES) == {"dahua"}


# ---------------------------------------------------------------- API with the mock adapter
def test_search_returns_periods_in_utc(client, rec):
    script()
    r = client.get(f"/api/nvr/devices/{rec}/recordings", params={"channel": 1, "start": "2026-10-30T00:00:00Z", "end": "2026-11-01T00:00:00Z"})
    assert r.status_code == 200
    j = r.json()
    assert j["count"] == 2 and j["periods"][0]["start"].endswith("Z") and j["covered_seconds"] == 10800


def test_search_with_nothing_recorded_says_so(client, rec):
    r = client.get(f"/api/nvr/devices/{rec}/recordings", params={"channel": 2, "start": "2026-10-30T00:00:00Z", "end": "2026-10-31T00:00:00Z"})
    assert r.status_code == 200 and r.json()["count"] == 0 and "no recording" in r.json()["note"]


def test_calendar_lists_local_days_with_footage(client, rec):
    script()
    r = client.get(f"/api/nvr/devices/{rec}/calendar", params={"channel": 1, "year": 2026, "month": 10})
    assert r.json()["days"] == ["2026-10-31"]  # 00:30-03:10 local and 11:00 local on the 31st; the Oct 30 21:30Z start is already the 31st locally


def test_bad_ranges_and_channels_are_422(client, rec):
    q = {"channel": 1, "start": "2026-10-31T10:00:00Z", "end": "2026-10-31T09:00:00Z"}
    assert client.get(f"/api/nvr/devices/{rec}/recordings", params=q).status_code == 422
    assert client.get(f"/api/nvr/devices/{rec}/recordings", params={**q, "start": "yesterday"}).status_code == 422
    assert client.get(f"/api/nvr/devices/{rec}/recordings", params={"channel": 0, "start": "2026-10-31T00:00:00Z", "end": "2026-10-31T01:00:00Z"}).status_code == 422
    assert client.get(f"/api/nvr/devices/{rec}/recordings", params={"channel": 1, "start": "2026-01-01T00:00:00Z", "end": "2026-10-31T01:00:00Z"}).status_code == 422


def test_storage_reports_capacity(client, rec):
    j = client.get(f"/api/nvr/devices/{rec}/storage").json()
    assert j["used_percent"] == 25.0 and j["free_bytes"] == 3 * 1024 ** 4 and "Retention" in j["note"]


def test_unsupported_operation_is_501_with_a_reason(client, rec):
    MockAdapter.unsupported = {"search"}
    r = client.get(f"/api/nvr/devices/{rec}/recordings", params={"channel": 1, "start": "2026-10-31T00:00:00Z", "end": "2026-10-31T01:00:00Z"})
    assert r.status_code == 501 and "does not support" in r.json()["detail"]


def test_refused_login_is_a_502_not_a_crash(client, rec):
    MockAdapter.fail_login = True
    r = client.get(f"/api/nvr/devices/{rec}/storage")
    assert r.status_code == 502 and "refused the login" in r.json()["detail"]


def test_capabilities_never_claim_hardware_verification(client, rec):
    caps = client.get(f"/api/nvr/devices/{rec}/capabilities").json()["capabilities"]
    assert caps and all(c["verified_on_hardware"] is False for c in caps.values())


def test_export_stores_clip_hash_user_time_and_downloads_identically(client, rec):
    script()
    r = client.post(f"/api/nvr/devices/{rec}/exports", json={"channel": 1, "start": "2026-10-31T08:00:00Z", "end": "2026-10-31T08:10:00Z"})
    assert r.status_code == 200, r.text
    x = r.json()
    assert x["status"] == "done" and x["requested_by"] and x["created_at"].endswith("Z") and len(x["sha256"]) == 64 and x["browser_playable"] is True
    d = client.get(f"/api/nvr/exports/{x['id']}/download")
    assert d.status_code == 200 and hashlib.sha256(d.content).hexdigest() == x["sha256"] and d.headers["x-evidence-sha256"] == x["sha256"]
    hist = client.get("/api/nvr/exports").json()
    assert hist[0]["id"] == x["id"] and hist[0]["recorder"] == "Main NVR"
    j = client.get("/api/audit?q=recording").json()
    rows = j if isinstance(j, list) else j.get("items", [])
    assert any("recording export" in a["action"] for a in rows)


def test_a_tampered_export_is_not_released(client, rec):
    script()
    x = client.post(f"/api/nvr/devices/{rec}/exports", json={"channel": 1, "start": "2026-10-31T08:00:00Z", "end": "2026-10-31T08:10:00Z"}).json()
    from app import playback
    import app.db as dbm
    with dbm.session_factory(system=True) as s:
        row = s.get(dbm.RecordingExport, x["id"])
        p = playback.export_dir(row.organization_id) / row.stored_name
    p.write_bytes(p.read_bytes() + b"x")
    r = client.get(f"/api/nvr/exports/{x['id']}/download")
    assert r.status_code == 409 and "no longer matches" in r.json()["detail"]


def test_export_of_nothing_is_recorded_as_a_failed_attempt(client, rec):
    r = client.post(f"/api/nvr/devices/{rec}/exports", json={"channel": 3, "start": "2026-10-31T08:00:00Z", "end": "2026-10-31T08:10:00Z"})
    assert r.status_code == 502
    h = client.get("/api/nvr/exports").json()
    assert h[0]["status"] == "failed" and h[0]["downloadable"] is False and h[0]["sha256"] == ""
    assert client.get(f"/api/nvr/exports/{h[0]['id']}/download").status_code == 404


def test_export_length_is_capped(client, rec):
    script()
    r = client.post(f"/api/nvr/devices/{rec}/exports", json={"channel": 1, "start": "2026-10-31T08:00:00Z", "end": "2026-10-31T09:00:00Z"})
    assert r.status_code == 422 and "at most 30 minutes" in r.json()["detail"]


def test_every_playback_route_requires_an_administrator(client, rec):
    from app.main import require_admin
    routes = [r for r in app.routes if getattr(r, "path", "").startswith("/api/nvr/") and any(k in r.path for k in ("recordings", "calendar", "storage", "exports", "capabilities"))]
    assert len(routes) == 8  # the seven recorder routes and the Dashboard's cached storage summary
    for r in routes:
        assert any(d.call is require_admin for d in r.dependant.dependencies), r.path


# ---------------------------------------------------------------- Dahua parser against an imitation of the documented HTTP answers
class FakeDahua:
    def __init__(self):
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                p = self.path
                if "factory.create" in p:
                    t = "result=7\r\n"
                elif "findFile" in p:
                    t = "\r\n"
                elif "findNextFile" in p:
                    t = ("found=2\r\nitems[0].StartTime=2026-10-31 11:00:00\r\nitems[0].EndTime=2026-10-31 11:30:00\r\nitems[0].Length=1000\r\n"
                         "items[1].StartTime=2026-10-31 11:30:00\r\nitems[1].EndTime=2026-10-31 12:00:00\r\nitems[1].Length=2000\r\n")
                elif "getDeviceAllInfo" in p:
                    t = "list.info[0].Detail[0].TotalBytes=1000\r\nlist.info[0].Detail[0].UsedBytes=250\r\n"
                else:
                    t = "ok\r\n"
                outer.paths.append(p)
                b = t.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.paths = []
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()


def test_dahua_adapter_parses_search_and_storage_and_closes_its_search():
    f = FakeDahua()
    try:
        a = recorders.DahuaAdapter("127.0.0.1", f.port, "u", "p")
        out = merge(a.search(1, dt("2026-10-31T00:00:00"), dt("2026-10-31T23:00:00")))
        assert len(out) == 1 and out[0].start == dt("2026-10-31T08:00:00") and out[0].end == dt("2026-10-31T09:00:00")  # 11:00-12:00 local = 08:00-09:00Z
        assert a.storage() == {"disks": 1, "total_bytes": 1000, "used_bytes": 250, "free_bytes": 750}
        assert any("action=close" in p for p in f.paths) and any("action=destroy" in p for p in f.paths)
        caps = a.capabilities()
        assert caps["browser_playback"]["supported"] and not caps["browser_playback"]["verified_on_hardware"], "implemented, but never claimed as verified"
        assert not caps["search"]["verified_on_hardware"]
        url = a.playback_url(3, dt("2026-10-31T05:00:00"), dt("2026-10-31T05:10:00"), 554)
        assert url == "rtsp://127.0.0.1:554/cam/playback?channel=3&starttime=2026_10_31_08_00_00&endtime=2026_10_31_08_10_00", "recorder-local time (UTC+3), no login in it"
    finally:
        f.stop()
