"""The two read-only data sources of the Dashboard: this computer's resources, and the cached disk capacity of the online recorders."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import recorder_monitor
from app import db as dbm
from app import nvr, playback, sysmon
from app.config import settings
from app.db import NvrDevice
from app.main import app
from app.recorders_mock import MockAdapter
from test_recorder_playback import rec  # noqa: F401

PW = "pw-test-1"


@pytest.fixture
def online(client, rec, monkeypatch):  # noqa: F811
    monkeypatch.setattr(playback, "_summary_cache", {})
    monkeypatch.setattr(nvr, "_blocked", {})
    monkeypatch.setattr(MockAdapter, "used", int(MockAdapter.total * 0.25))
    MockAdapter.calls = []
    real = MockAdapter.storage

    def counted(self):
        type(self).calls.append(("storage", None))
        return real(self)
    monkeypatch.setattr(MockAdapter, "storage", counted)
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.scalar(select(NvrDevice))
        d.status, d.enabled = "online", True
        db.commit()
        recorder_monitor.monitor.record(d.id, True)  # a fresh, successful reachability check: the live status is what the Dashboard trusts
    return client


def set_status(status, enabled=True):
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        d = db.scalar(select(NvrDevice))
        d.status, d.enabled = status, enabled
        db.commit()


def storage_calls():
    return [c for c in MockAdapter.calls if c[0] == "storage"]


def test_resources_are_measured_numbers_or_an_honest_none(client):
    r = client.get("/api/system/resources")
    assert r.status_code == 200
    j = r.json()
    if j["available"]:
        assert 0 <= j["cpu_percent"] <= 100 and 0 < j["ram_percent"] <= 100
        assert j["ram_total_bytes"] > j["ram_used_bytes"] > 0
        assert set(j["network"]) == {"rx_bps", "tx_bps", "total_bps"}
    else:
        assert j["cpu_percent"] is None and j["reason"]
    assert TestClient(app).get("/api/system/resources").status_code in (401, 403)


def test_without_the_measurement_library_nothing_is_invented(monkeypatch):
    monkeypatch.setattr(sysmon, "psutil", None)
    j = sysmon.resources()
    assert j["available"] is False and j["cpu_percent"] is None and j["ram_percent"] is None and j["network"]["total_bps"] is None


def test_network_rate_is_none_until_two_readings_exist(monkeypatch):
    class C:
        def __init__(self, rx, tx):
            self.bytes_recv, self.bytes_sent = rx, tx

    class P:
        reads = iter([C(1000, 500), C(3000, 1500)])

        @staticmethod
        def net_io_counters():
            return next(P.reads)

    monkeypatch.setattr(sysmon, "psutil", P)
    monkeypatch.setattr(sysmon, "_net", {"t": None, "rx": 0, "tx": 0, "rx_bps": None, "tx_bps": None})
    assert sysmon._network(100.0)["total_bps"] is None
    got = sysmon._network(102.0)
    assert got == {"rx_bps": 1000.0, "tx_bps": 500.0, "total_bps": 1500.0}


def test_an_online_recorder_reports_capacity_with_a_level_and_is_asked_once_per_ten_minutes(online):
    j = online.get("/api/nvr/storage-summary").json()
    assert len(j) == 1 and j[0]["status"] == "online" and j[0]["error"] is None
    assert j[0]["storage"]["used_percent"] == 25.0 and j[0]["storage"]["level"] == "ok"
    online.get("/api/nvr/storage-summary")
    online.get("/api/nvr/storage-summary")
    assert len(storage_calls()) == 1
    assert PW not in online.get("/api/nvr/storage-summary").text


def test_a_recorder_that_is_not_online_is_never_contacted(online):
    """Not online = the LIVE status (recorder_monitor) is unreachable, offline (login refused), unknown or disabled. The stored status alone decides nothing."""
    with dbm.session_factory(org_id=settings.default_org_id) as db:
        rid = db.scalar(select(NvrDevice)).id
    m = recorder_monitor.monitor
    cases = (("unreachable", lambda: (m.record(rid, False, "no answer"), m.record(rid, False, "no answer")), True),
             ("login_refused", lambda: m.record_check(rid, {"ok": False, "stage": "auth", "message": "The recorder refused the login"}), True),
             ("unknown", lambda: m.forget(rid), True),
             ("disabled", lambda: m.record(rid, True), False))
    for expected, make, enabled in cases:
        m.forget(rid)
        make()
        set_status("online", enabled)  # the stored value always says online: it must not matter
        playback._summary_cache.clear()
        j = online.get("/api/nvr/storage-summary").json()
        assert j[0]["status"] == expected and j[0]["storage"] is None and j[0]["error"] is None, expected
    assert storage_calls() == []


def test_a_failed_read_is_reported_and_not_repeated_until_the_cache_expires(online, monkeypatch):
    monkeypatch.setattr(MockAdapter, "unsupported", {"storage"})
    first = online.get("/api/nvr/storage-summary").json()[0]
    assert first["storage"] is None and first["error"]
    before = len(MockAdapter.calls)
    online.get("/api/nvr/storage-summary")
    assert len(MockAdapter.calls) == before


def test_the_summary_needs_a_login(online):
    assert TestClient(app).get("/api/nvr/storage-summary").status_code in (401, 403)


def test_a_reviewer_cannot_read_recorder_storage(online):
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert rev.get("/api/nvr/storage-summary").status_code == 403
    assert rev.get("/api/system/resources").status_code == 200  # this computer's load is not recorder data
