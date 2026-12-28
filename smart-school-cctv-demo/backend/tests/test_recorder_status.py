"""Live recorder status (recorder_monitor, Option A approved 2026-11-06): never 'online' from a stored value, no database writes by the monitor,
no login by the probe, and every API answer derives the status from the same function."""
import hashlib
import socket
import threading
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select, text

from app import db as dbm
from app import nvr, playback, recorder_monitor
from app.config import settings
from app.db import NvrDevice
from app.recorder_monitor import RecorderMonitor, connection_state, tcp_reachable
from app.recorders_mock import MockAdapter
from tests.test_recorder_playback import rec  # noqa: F401 - the registered mock recorder fixture


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def dev(**kw):
    base = dict(id=1, enabled=True, status="online", status_message="old message", last_checked_at=datetime(2026, 11, 1, 9, 20, 22))
    base.update(kw)
    return SimpleNamespace(**base)


def mon(clock=None, probe=None, recs=None):
    return RecorderMonitor(probe=probe or (lambda h, p, t: (True, "")), clock=clock or Clock(), list_recorders=lambda: recs or [])


# ---------------------------------------------------------------- the state rules
def test_a_stored_online_value_alone_is_never_reported_as_online():
    s = connection_state(dev(status="online"), mon())
    assert s["status"] == "unknown" and s["connection"]["state"] == "unknown" and s["connection"]["source"] == "none"
    assert s["last_known"] == {"status": "online", "checked_at": "2026-11-01T09:20:22Z", "source": "manual_check", "message": "old message"}


def test_success_is_online_at_once_and_one_failure_does_not_flip_it():
    c = Clock(); m = mon(c)
    m.record(1, True)
    assert connection_state(dev(), m)["status"] == "online"
    c.t += 60; m.record(1, False, "no answer from 192.0.2.1 on ports 80 and 554")
    s = connection_state(dev(), m)
    assert s["status"] == "online" and s["connection"]["consecutive_failures"] == 1 and "confirming" in s["connection"]["message"]
    c.t += 60; m.record(1, False, "no answer from 192.0.2.1 on ports 80 and 554")
    s = connection_state(dev(), m)
    assert s["status"] == "unreachable" and s["connection"]["state"] == "unreachable" and s["connection"]["consecutive_failures"] == 2
    assert s["connection"]["last_success_at"] is not None and "no answer" in s["connection"]["message"]
    c.t += 60; m.record(1, True)
    assert connection_state(dev(), m)["status"] == "online"


def test_from_unknown_two_failures_are_needed_before_unreachable():
    m = mon(); m.record(1, False, "no answer")
    assert connection_state(dev(), m)["status"] == "unknown"
    m.record(1, False, "no answer")
    assert connection_state(dev(), m)["status"] == "unreachable"


def test_a_check_older_than_the_stale_limit_is_unknown():
    c = Clock(); m = mon(c); m.record(1, True)
    c.t += settings.recorder_stale_after_s + 1
    s = connection_state(dev(), m)
    assert s["status"] == "unknown" and s["connection"]["stale"] is True and s["connection"]["last_success_at"]


def test_disabled_recorders_are_reported_disabled_and_never_probed():
    probed = []
    m = mon(probe=lambda h, p, t: probed.append(h) or (True, ""), recs=[])  # the list only ever holds ENABLED recorders
    m.probe_once()
    assert probed == [] and connection_state(dev(enabled=False), m)["status"] == "disabled"


def test_manual_check_results_feed_the_live_status():
    m = mon()
    m.record_check(1, {"ok": True, "stage": "ok", "message": "Connected"})
    assert connection_state(dev(), m)["status"] == "online"
    m.record_check(1, {"ok": False, "stage": "auth", "message": "The recorder refused the login"})
    s = connection_state(dev(), m)
    assert s["connection"]["state"] == "offline" and s["status"] == "login_refused" and "refused" in s["connection"]["message"]
    m.record_check(1, {"ok": False, "stage": "api", "message": "not a Dahua API"})
    assert connection_state(dev(), m)["status"] == "error"
    m.record_check(1, {"ok": False, "stage": "auth", "blocked": True, "message": "Not tried"})  # a check that was not tried tells nothing
    assert connection_state(dev(), m)["status"] == "error"
    m.record_check(1, {"ok": True, "stage": "ok", "message": "Connected"})
    assert connection_state(dev(), m)["status"] == "online"


def test_unreachable_wins_over_an_old_login_refusal():
    m = mon()
    m.record_check(1, {"ok": False, "stage": "auth", "message": "refused"})
    m.record(1, False, "no answer"); m.record(1, False, "no answer")
    assert connection_state(dev(), m)["status"] == "unreachable"


def test_forgetting_a_recorder_resets_it_to_unknown():
    m = mon(); m.record(1, True); m.forget(1)
    assert connection_state(dev(), m)["status"] == "unknown"


# ---------------------------------------------------------------- the probe and the loop
def test_the_probe_only_opens_a_tcp_connection_and_sends_nothing():
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    port = srv.getsockname()[1]
    got = []

    def accept():
        conn, _ = srv.accept()
        conn.settimeout(1)
        try:
            got.append(conn.recv(10))
        except OSError:
            got.append(b"<timeout>")
        conn.close()
    t = threading.Thread(target=accept); t.start()
    ok, msg = tcp_reachable("127.0.0.1", (port,), 2)
    t.join(3); srv.close()
    assert ok and msg == "" and got == [b""], "the probe connects and closes without sending a single byte (no login)"


def test_a_closed_port_an_unknown_address_and_a_timeout_are_failures_with_words(monkeypatch):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    ok, msg = tcp_reachable("127.0.0.1", (port,), 1)
    assert not ok and f"no answer from 127.0.0.1 on port {port}" in msg
    # tests may not touch the real network, so the name lookup failure and the timeout are simulated at the socket call
    def no_name(*a, **k):
        raise socket.gaierror("name not known")
    monkeypatch.setattr(socket, "create_connection", no_name)
    ok, msg = tcp_reachable("no-such-host.invalid", (80,), 1)
    assert not ok and "could not be found" in msg
    def slow(*a, **k):
        raise socket.timeout("timed out")
    monkeypatch.setattr(socket, "create_connection", slow)
    ok, msg = tcp_reachable("192.0.2.1", (80, 554), 3)
    assert not ok and "no answer from 192.0.2.1 on ports 80 and 554" in msg and "TimeoutError" in msg


def test_one_failing_recorder_never_stops_the_others_or_the_loop():
    def probe(host, ports, timeout):
        if host == "bad":
            raise RuntimeError("boom")
        return True, ""
    recs = [{"id": 1, "host": "bad", "port": 554, "http_port": 80}, {"id": 2, "host": "good", "port": 554, "http_port": 80}]
    m = mon(probe=probe, recs=recs)
    assert m.probe_once() == 2 and m.errors == 1
    assert m.snapshot(1).failures == 1 and m.snapshot(2).last_ok is True


def test_a_database_failure_while_listing_does_not_kill_the_monitor():
    def broken():
        raise OSError("database locked")
    m = RecorderMonitor(probe=lambda h, p, t: (True, ""), list_recorders=broken)
    assert m.probe_once() == 0 and m.errors == 1


def test_each_recorder_is_probed_on_its_web_and_rtsp_ports_with_the_configured_timeout():
    seen = []
    m = mon(probe=lambda h, p, t: seen.append((h, p, t)) or (True, ""), recs=[{"id": 1, "host": "10.0.0.5", "port": 554, "http_port": 80}])
    m.probe_once()
    assert seen == [("10.0.0.5", (80, 554), settings.recorder_probe_timeout_s)]


def test_the_thread_starts_and_stops_cleanly():
    m = mon()
    m.start(); assert m.running()
    m.stop(); assert not m.running()


def test_approved_defaults():
    assert (settings.recorder_probe_interval_s, settings.recorder_probe_timeout_s, settings.recorder_down_after, settings.recorder_stale_after_s) == (60, 3, 2, 180)


# ---------------------------------------------------------------- against the application and its database
def _hash(db, table):
    rows = db.execute(text(f"SELECT * FROM {table} ORDER BY 1")).all()
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def test_the_monitor_never_writes_to_the_database(client, rec):  # noqa: F811
    writes = []
    eng = dbm._engine

    def spy(conn, cursor, statement, params, context, executemany):
        if not statement.lstrip().upper().startswith(("SELECT", "PRAGMA")):
            writes.append(statement.split()[0])
    tables = ("nvr_devices", "cameras", "recording_index", "recording_scan_state", "audit_log")
    with dbm.session_factory(system=True) as db:
        before = {t: _hash(db, t) for t in tables}
    real = recorder_monitor.RecorderMonitor(probe=lambda h, p, t: (False, "no answer"))  # the real recorder list query, a fake network
    event.listen(eng, "before_cursor_execute", spy)
    try:
        for _ in range(5):
            assert real.probe_once() == 1
        with dbm.session_factory(org_id=settings.default_org_id) as db:
            d = db.get(NvrDevice, rec)
            for _ in range(3):
                connection_state(d, real)
    finally:
        event.remove(eng, "before_cursor_execute", spy)
    with dbm.session_factory(system=True) as db:
        after = {t: _hash(db, t) for t in tables}
    assert writes == [], f"the monitor wrote to the database: {writes}"
    assert before == after, "recorder, camera, recording and audit rows are byte-for-byte unchanged"
    assert real.snapshot(rec).failures == 5


def test_the_api_reports_live_status_and_keeps_the_stored_value_as_last_known(client, rec):  # noqa: F811
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.get(NvrDevice, rec); d.status = "online"; db.commit()
    one = next(x for x in client.get("/api/nvr/devices").json() if x["id"] == rec)
    assert one["status"] == "unknown" and one["connection"]["state"] == "unknown" and one["last_known"]["status"] == "online"
    recorder_monitor.monitor.record(rec, False, "no answer"); recorder_monitor.monitor.record(rec, False, "no answer")
    one = next(x for x in client.get("/api/nvr/devices").json() if x["id"] == rec)
    assert one["status"] == "unreachable" and one["connection"]["consecutive_failures"] == 2
    for key in ("id", "name", "host", "port", "http_port", "enabled", "channels", "cameras", "status_message", "last_checked_at"):
        assert key in one, f"existing field {key} is kept"


def test_the_dashboard_never_asks_storage_from_a_recorder_that_is_not_live(client, rec, monkeypatch):  # noqa: F811
    monkeypatch.setattr(playback, "_summary_cache", {})
    MockAdapter.calls = []
    real = MockAdapter.storage
    monkeypatch.setattr(MockAdapter, "storage", lambda self: (type(self).calls.append(("storage", None)), real(self))[1])
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.get(NvrDevice, rec); d.status = "online"; db.commit()  # the stored value says online...
    row = client.get("/api/nvr/storage-summary").json()[0]
    assert row["status"] == "unknown" and row["storage"] is None and MockAdapter.calls == [], "...but nothing confirmed it, so the recorder is not contacted"
    recorder_monitor.monitor.record(rec, True)
    row = client.get("/api/nvr/storage-summary").json()[0]
    assert row["status"] == "online" and row["connection"]["state"] == "online" and len(MockAdapter.calls) == 1


def test_device_list_storage_summary_and_check_agree(client, rec):  # noqa: F811
    recorder_monitor.monitor.record(rec, False, "x"); recorder_monitor.monitor.record(rec, False, "x")
    a = next(x for x in client.get("/api/nvr/devices").json() if x["id"] == rec)["status"]
    b = client.get("/api/nvr/storage-summary").json()[0]["status"]
    assert a == b == "unreachable"


def test_changing_the_recorder_address_forgets_its_live_status(client, rec):  # noqa: F811
    recorder_monitor.monitor.record(rec, True)
    r = client.put(f"/api/nvr/devices/{rec}", json={"host": "127.0.0.2"})
    assert r.status_code == 200, r.text
    assert recorder_monitor.monitor.snapshot(rec) is None


def test_recorder_details_never_asks_disks_or_schedules_from_a_recorder_that_is_not_live(client, rec, monkeypatch):  # noqa: F811
    calls = []
    orig_storage, orig_sched = MockAdapter.storage, MockAdapter.schedules
    monkeypatch.setattr(MockAdapter, "storage", lambda self: (calls.append("storage"), orig_storage(self))[1])
    monkeypatch.setattr(MockAdapter, "schedules", lambda self, chans: (calls.append("schedules"), orig_sched(self, chans))[1])
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.get(NvrDevice, rec); d.status = "online"; db.commit()  # stored online, not confirmed live
    m = recorder_monitor.monitor
    cases = {"unknown": lambda: None,
             "unreachable": lambda: (m.record(rec, False, "no answer"), m.record(rec, False, "no answer")),
             "offline": lambda: m.record_check(rec, {"ok": False, "stage": "auth", "message": "refused"})}
    for state, make in cases.items():
        m.forget(rec); make()
        r = client.get(f"/api/nvr/devices/{rec}/recording-status").json()
        assert r["connection"]["state"] == state
        assert r["storage"]["skipped"] is True and r["storage"]["error"].startswith("Not requested: the recorder is"), state
        assert all(x["skipped"] and x["error"].startswith("Not requested") for x in r["schedules"]), state
        assert isinstance(r["retention"], list), "the local index part is still answered"
    assert calls == [], "the recorder was never contacted"
    m.forget(rec); m.record(rec, True)
    r = client.get(f"/api/nvr/devices/{rec}/recording-status").json()
    assert r["connection"]["state"] == "online" and not (r["storage"] or {}).get("skipped") and "storage" in calls
