"""Camera health incident engine (Phase 1B, observe-only): disconnection, recovery, flapping, duplicate prevention, restart recovery, recorder outages.
Time is simulated (a fake clock moves in 5-second steps), nothing is real, and nothing may be sent or contacted."""
import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app import crypto, groups, health, incidents, nvr
from app import db as dbm
from app.config import settings
from app.db import AuditLog, Camera, HealthIncident, HealthIncidentEvent, NvrDevice, NotificationLog
from app.main import app
from conftest import sign_in_as

STEP = 5.0


class Rig:
    """Two fake clocks, one IP camera with a tracker the test drives, and engines to tick. `now` is the MONOTONIC clock (the incident timers use it); the WALL clock is
    now + wall_offset, so a test can step the system time without any real time passing (a sync, a manual correction)."""

    def __init__(self, monkeypatch):
        self.now = 1_000_000.0
        self.wall_offset = 0.0
        monkeypatch.setattr(incidents, "mono", lambda: self.now)
        monkeypatch.setattr(incidents, "clock", lambda: self.wall())
        monkeypatch.setattr(health, "clock", lambda: self.wall())
        monkeypatch.setattr(settings, "incident_warmup_s", 0)
        monkeypatch.setattr(settings, "incident_nvr_check_s", STEP)
        health.reset_all_trackers()
        with dbm.session_factory(org_id=1) as s:
            br = s.scalars(select(dbm.Branch)).first()
            cam = Camera(code="IP-1", name="Gate", branch_id=br.id, source_type="ip", status="online", source_url_enc=crypto.encrypt_text("rtsp://admin:secret@10.0.0.9:554/ch1"))
            s.add(cam)
            s.commit()
            self.cam_id = cam.id
        self.tr = health.get_tracker(self.cam_id)
        self.eng = incidents.Engine()
        self.eng.recorder_probe = lambda d: incidents.Sample(False)

    def wall(self):
        return self.now + self.wall_offset

    def up(self):
        self.tr.connected, self.tr.reconnecting = True, False
        self.tr.last_frame_at = self.wall()
        self.tr.last_connected_at = self.tr.last_connected_at or self.wall()

    def down(self, err="Connection timed out"):
        self.tr.connected, self.tr.reconnecting = False, True
        self.tr.last_error, self.tr.last_error_at = err, self.wall()

    def reconnect(self):
        self.tr.total_reconnects += 1

    def run(self, seconds, state="up", eng=None):
        for _ in range(int(seconds / STEP)):
            self.now += STEP
            if state == "up":
                self.up()
            elif state == "down":
                self.down()
            (eng or self.eng).tick()

    def incidents(self, kind=None, state="all"):
        with dbm.session_factory(system=True) as s:
            q = select(HealthIncident).order_by(HealthIncident.id)
            if kind:
                q = q.where(HealthIncident.kind == kind)
            rows = s.scalars(q).all()
            return [r for r in rows if state == "all" or (state == "open") == (r.closed_at is None)]

    def events(self, iid):
        with dbm.session_factory(system=True) as s:
            return [e.event for e in s.scalars(select(HealthIncidentEvent).where(HealthIncidentEvent.incident_id == iid).order_by(HealthIncidentEvent.id))]


@pytest.fixture
def rig(client, monkeypatch):
    return Rig(monkeypatch)


# ---------------------------------------------------------------- disconnection and recovery
def test_a_short_drop_never_becomes_an_incident(rig):
    rig.run(20, "up")
    rig.run(20, "down")  # shorter than the 30 s grace
    rig.run(60, "up")
    assert rig.incidents() == []


def test_a_disconnection_opens_exactly_one_incident_after_the_grace_period(rig):
    rig.run(20, "up")
    rig.run(25, "down")
    assert rig.incidents() == []  # not yet confirmed
    rig.run(10, "down")
    [i] = rig.incidents(incidents.CAMERA_DOWN)
    assert i.state == "open" and i.closed_at is None and i.camera_id == rig.cam_id and "IP-1" in i.summary and "Connection timed out" in i.summary
    rig.run(600, "down")  # a long outage is still one incident, with no repeated openings
    assert len(rig.incidents()) == 1
    assert rig.events(i.id) == ["opened"]
    with dbm.session_factory(org_id=1) as s:
        assert [a.action for a in s.scalars(select(AuditLog).where(AuditLog.action.like("health incident #%")))] == [f"health incident #{i.id} opened"]


def test_recovery_then_closure_are_recorded_in_order(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    [i] = rig.incidents()
    rig.run(15, "up")
    assert rig.incidents()[0].state == "open"  # healthy, but not for long enough yet
    rig.run(10, "up")
    j = rig.incidents()[0]
    assert j.state == "recovering" and j.recovered_at is not None and j.closed_at is None
    rig.run(100, "up")
    assert rig.incidents()[0].state == "recovering"  # still inside the hold
    rig.run(30, "up")
    j = rig.incidents()[0]
    assert j.state == "closed" and j.closed_at is not None
    assert rig.events(i.id) == ["opened", "recovered", "closed"]
    with dbm.session_factory(org_id=1) as s:
        assert {a.action for a in s.scalars(select(AuditLog).where(AuditLog.action.like("health incident #%")))} == {f"health incident #{i.id} opened", f"health incident #{i.id} closed"}


def test_flapping_reopens_the_same_incident_and_does_not_renotify(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    [i] = rig.incidents()
    first_would_notify = i.would_notify_at
    rig.run(30, "up")  # recovering
    assert rig.incidents()[0].state == "recovering"
    rig.run(40, "down")  # fails again before the hold ends
    [j] = rig.incidents()
    assert j.id == i.id and j.state == "open" and j.flap_count == 1 and j.recovered_at is None
    assert j.would_notify_at == first_would_notify  # one notification per incident, never repeated by a flap
    rig.run(30, "up")
    rig.run(40, "down")
    assert [x.flap_count for x in rig.incidents()] == [2] and len(rig.incidents()) == 1
    assert rig.events(i.id) == ["opened", "recovered", "reopened", "recovered", "reopened"]


def test_a_brief_blip_while_recovering_neither_reopens_nor_closes_early(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    rig.run(30, "up")
    assert rig.incidents()[0].state == "recovering"
    rig.run(10, "down")  # shorter than the grace
    rig.run(40, "up")
    j = rig.incidents()[0]
    assert j.state == "recovering" and j.flap_count == 0 and j.closed_at is None  # the hold starts over after the blip
    rig.run(130, "up")
    assert rig.incidents()[0].state == "closed"


def test_a_fault_after_closure_is_a_new_incident(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    rig.run(190, "up")
    assert [i.state for i in rig.incidents()] == ["closed"]
    rig.run(40, "down")
    rows = rig.incidents()
    assert [i.state for i in rows] == ["closed", "open"] and rows[0].id != rows[1].id


def test_connected_but_no_frames_counts_as_down(rig):
    rig.run(10, "up")
    for _ in range(16):
        rig.now += STEP
        rig.tr.connected, rig.tr.reconnecting = True, False  # frames stopped arriving
        rig.eng.tick()
    [i] = rig.incidents()
    assert "no frames" in i.summary


# ---------------------------------------------------------------- unstable connections
def test_an_unstable_connection_opens_one_unstable_incident_and_clears_with_hysteresis(rig):
    rig.run(10, "up")
    for _ in range(3):  # three reconnects in a few minutes
        rig.reconnect()
        rig.run(30, "up")
    [u] = rig.incidents(incidents.CAMERA_UNSTABLE)
    assert u.state == "open" and "3 reconnects" in u.summary
    assert rig.incidents(incidents.CAMERA_DOWN) == []  # it was never down for the grace period
    rig.reconnect()
    rig.run(60, "up")
    assert len(rig.incidents(incidents.CAMERA_UNSTABLE)) == 1  # more flapping: still one incident
    rig.run(settings.incident_flap_window_s + 60, "up")  # quiet for longer than the window
    assert rig.incidents(incidents.CAMERA_UNSTABLE)[0].state in ("recovering", "closed")
    rig.run(200, "up")
    assert rig.incidents(incidents.CAMERA_UNSTABLE)[0].state == "closed"


def test_two_reconnects_are_not_unstable(rig):
    rig.run(10, "up")
    for _ in range(2):
        rig.reconnect()
        rig.run(30, "up")
    assert rig.incidents() == []


# ---------------------------------------------------------------- duplicates
def test_the_database_allows_one_open_incident_per_subject_and_fault_type(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    [i] = rig.incidents()
    with dbm.session_factory(system=True) as s:
        s.add(HealthIncident(organization_id=i.organization_id, kind=i.kind, subject_key=i.subject_key, camera_id=i.camera_id))
        with pytest.raises(IntegrityError):
            s.commit()
    with dbm.session_factory(system=True) as s:  # a different fault type of the same camera is allowed
        s.add(HealthIncident(organization_id=i.organization_id, kind=incidents.CAMERA_UNSTABLE, subject_key=i.subject_key, camera_id=i.camera_id))
        s.commit()


def test_opening_twice_at_the_same_moment_leaves_one_incident(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    with dbm.session_factory(system=True) as s:
        rig.eng._open(s, 1, f"camera:{rig.cam_id}", incidents.CAMERA_DOWN, "IP-1", incidents.Sample(True, "again"), rig.cam_id, None)  # a racing writer
    assert len(rig.incidents(incidents.CAMERA_DOWN)) == 1


# ---------------------------------------------------------------- restart recovery
def test_after_a_restart_an_open_incident_is_continued_not_duplicated(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    [i] = rig.incidents()
    again = incidents.Engine()  # the server restarted: new engine, no memory of timers
    again.recorder_probe = rig.eng.recorder_probe
    rig.run(120, "down", eng=again)
    assert [x.id for x in rig.incidents()] == [i.id]
    rig.run(25, "up", eng=again)
    assert rig.incidents()[0].state == "recovering"
    rig.run(130, "up", eng=again)
    assert rig.incidents()[0].state == "closed" and len(rig.incidents()) == 1
    assert rig.events(i.id) == ["opened", "recovered", "closed"]


def test_after_a_restart_a_recovering_incident_reopens_if_the_fault_returns(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    rig.run(30, "up")
    assert rig.incidents()[0].state == "recovering"
    again = incidents.Engine()
    again.recorder_probe = rig.eng.recorder_probe
    rig.run(40, "down", eng=again)
    [j] = rig.incidents()
    assert j.state == "open" and j.flap_count == 1


def test_the_engine_judges_nothing_while_warming_up_after_a_start(rig, monkeypatch):
    monkeypatch.setattr(settings, "incident_warmup_s", 60)
    eng = incidents.Engine()
    eng.recorder_probe = rig.eng.recorder_probe
    rig.run(55, "down", eng=eng)  # workers are still connecting after a start
    assert rig.incidents() == []
    rig.run(30, "down", eng=eng)
    assert rig.incidents() == []  # judging began at ~60 s; the grace period counts from there
    rig.run(30, "down", eng=eng)
    assert len(rig.incidents()) == 1


# ---------------------------------------------------------------- unknown is never a verdict
def test_an_unmonitored_camera_never_gets_an_incident(rig):
    rig.eng.monitored = lambda cam_id: False
    rig.run(300, "down")
    assert rig.incidents() == []


def test_unknown_never_closes_an_incident_and_breaks_a_recovery_timer(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    rig.run(15, "up")  # 15 s of the 20 s needed
    rig.eng.monitored = lambda cam_id: False
    rig.run(300, "up")  # the gap is not counted as healthy
    assert rig.incidents()[0].state == "open"
    rig.eng.monitored = lambda cam_id: True
    rig.run(10, "up")
    assert rig.incidents()[0].state == "open"  # the timer restarted after the gap
    rig.run(15, "up")
    assert rig.incidents()[0].state == "recovering"


def test_kinds_the_engine_cannot_judge_are_ignored(rig):
    with dbm.session_factory(org_id=1) as s:
        for code, kind, enc in (("W-1", "webcam", None), ("S-1", "simulated", None), ("N-1", "ip", None)):
            br = s.scalars(select(dbm.Branch)).first()
            s.add(Camera(code=code, name=code, branch_id=br.id, source_type=kind, status="offline", source_url_enc=enc))
        s.commit()
    rig.run(300, "up")
    assert rig.incidents() == [] and health.peek_tracker(999999) is None


def test_looking_at_a_camera_does_not_create_trackers(rig):
    health.reset_all_trackers()
    for _ in range(5):
        rig.now += STEP
        rig.eng.tick()
    assert health.peek_tracker(rig.cam_id) is None
    assert rig.incidents() == []


# ---------------------------------------------------------------- recorder (NVR) outages
@pytest.fixture
def recorder(client):
    with dbm.session_factory(org_id=1) as s:
        d = NvrDevice(name="Main NVR", host="10.0.0.5", port=554, http_port=80, username="admin", password_enc=crypto.encrypt_text("nvr-secret"), enabled=True, status="online")
        s.add(d)
        s.commit()
        return d.id


def nvr_rows():
    with dbm.session_factory(system=True) as s:
        return hashlib.sha256(json.dumps([list(map(str, r)) for r in s.execute(text("SELECT * FROM nvr_devices ORDER BY id")).fetchall()]).encode()).hexdigest()


def test_a_recorder_outage_opens_recovers_and_closes(rig, recorder, monkeypatch):
    def no_login(*a, **k):
        raise AssertionError("the recorder check must not log in")
    monkeypatch.setattr(nvr, "http_get", no_login)
    monkeypatch.setattr(nvr, "device_channels", no_login)
    before = nvr_rows()
    state = {"down": True}
    rig.eng.recorder_probe = lambda d: incidents.Sample(True, "no answer from 10.0.0.5") if state["down"] else incidents.Sample(False)
    rig.run(60, "up")
    assert rig.incidents(incidents.NVR_DOWN) == []  # inside the grace period
    rig.run(40, "up")
    [i] = rig.incidents(incidents.NVR_DOWN)
    assert i.state == "open" and i.nvr_id == recorder and "Main NVR" in i.summary
    rig.run(200, "up")
    assert len(rig.incidents(incidents.NVR_DOWN)) == 1  # one incident however long it lasts
    state["down"] = False
    rig.run(25, "up")
    assert rig.incidents(incidents.NVR_DOWN)[0].state == "recovering"
    rig.run(130, "up")
    assert rig.incidents(incidents.NVR_DOWN)[0].state == "closed"
    assert rig.events(i.id) == ["opened", "recovered", "closed"]
    assert nvr_rows() == before  # the recorder's record (status, last check, channels) was never touched


def test_a_recorder_that_comes_back_and_fails_again_reopens_the_same_incident(rig, recorder):
    state = {"down": True}
    rig.eng.recorder_probe = lambda d: incidents.Sample(True, "no answer") if state["down"] else incidents.Sample(False)
    rig.run(100, "up")
    state["down"] = False
    rig.run(30, "up")
    state["down"] = True
    rig.run(100, "up")
    [i] = rig.incidents(incidents.NVR_DOWN)
    assert i.state == "open" and i.flap_count == 1


def test_a_recorder_switched_off_is_not_an_outage(rig, recorder):
    with dbm.session_factory(org_id=1) as s:
        s.get(NvrDevice, recorder).enabled = False
        s.commit()
    rig.eng.recorder_probe = lambda d: incidents.Sample(True, "no answer")
    rig.run(300, "up")
    assert rig.incidents(incidents.NVR_DOWN) == []


def test_the_recorder_probe_is_a_plain_tcp_connect(recorder, monkeypatch):
    seen = []
    monkeypatch.setattr(incidents, "tcp_probe", lambda host, port, timeout=3.0: seen.append((host, port)) or False)
    with dbm.session_factory(org_id=1) as s:
        r = incidents.probe_recorder(s.get(NvrDevice, recorder))
    assert r.bad and seen == [("10.0.0.5", 80), ("10.0.0.5", 554)] and "nvr-secret" not in r.detail
    monkeypatch.setattr(incidents, "tcp_probe", lambda host, port, timeout=3.0: port == 554)
    with dbm.session_factory(org_id=1) as s:
        assert not incidents.probe_recorder(s.get(NvrDevice, recorder)).bad  # either port answering is enough


# ---------------------------------------------------------------- observe-only guarantees
def test_nothing_is_sent_and_the_dry_run_counts_only_eligible_officers(rig, client, monkeypatch):
    sent = []
    from app import notify
    for name in ("send_sms", "send_email", "smtp_send", "send_alert_email"):
        if hasattr(notify, name):
            monkeypatch.setattr(notify, name, lambda *a, **k: sent.append(a))
    with dbm.session_factory(org_id=1) as s:  # one group holding the camera, one active and one inactive officer allowed to receive camera faults
        g = dbm.CameraGroup(name="Gate")
        s.add(g)
        s.flush()
        s.add(dbm.CameraGroupMember(group_id=g.id, camera_id=rig.cam_id))
        on = dbm.Officer(full_name="On", designation="d", mobile_enc=crypto.encrypt_text("+252611111111"), mobile_hash="a", active=True)
        off = dbm.Officer(full_name="Off", designation="d", mobile_enc=crypto.encrypt_text("+252622222222"), mobile_hash="b", active=False)
        s.add_all([on, off])
        s.flush()
        s.add_all([dbm.OfficerAssignment(officer_id=on.id, group_id=g.id, receive_fault=True), dbm.OfficerAssignment(officer_id=off.id, group_id=g.id, receive_fault=True)])
        s.commit()
    with dbm.session_factory(system=True) as s:
        alerts_before, logs_before = len(s.scalars(select(dbm.Alert)).all()), len(s.scalars(select(NotificationLog)).all())
    rig.run(10, "up")
    rig.run(40, "down")
    rig.run(60, "up")
    rig.run(40, "down")  # opened, recovered, re-opened
    [i] = rig.incidents()
    assert i.would_notify_count == 1 and i.would_notify_at is not None and i.mode == "observe_only"  # the inactive officer is not counted
    assert sent == []
    with dbm.session_factory(system=True) as s:
        assert len(s.scalars(select(NotificationLog)).all()) == logs_before  # no delivery record of any kind was written
        assert len(s.scalars(select(dbm.Alert)).all()) == alerts_before  # and no alert was created
    dump = json.dumps(client.get(f"/api/health-incidents/{i.id}").json())
    assert "+2526" not in dump and "mobile" not in dump and '"notification_sent": false' in dump


def test_existing_cameras_mappings_and_health_rows_are_untouched(rig, recorder):
    def fp():
        with dbm.session_factory(system=True) as s:
            return [hashlib.sha256(json.dumps([list(map(str, r)) for r in s.execute(text(f"SELECT * FROM {t} ORDER BY 1")).fetchall()]).encode()).hexdigest()
                    for t in ("cameras", "camera_health", "camera_health_buckets", "nvr_devices", "camera_group_members", "students", "face_templates")]
    before = fp()
    rig.run(10, "up")
    rig.run(60, "down")
    rig.run(200, "up")
    rig.run(60, "down")
    assert rig.incidents()
    assert fp() == before


def test_errors_are_shown_without_credentials(rig):
    rig.run(10, "up")
    for _ in range(10):
        rig.now += STEP
        rig.down("could not open rtsp://admin:secret@10.0.0.9:554/ch1 (timeout)")
        rig.eng.tick()
    [i] = rig.incidents()
    assert "secret" not in i.summary and "admin" not in i.summary and "***" in i.summary
    assert "secret" not in " ".join(rig.events(i.id))
    with dbm.session_factory(system=True) as s:
        assert all("secret" not in e.detail for e in s.scalars(select(HealthIncidentEvent)))


def test_a_changed_error_is_logged_as_an_update_but_not_every_tick(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    [i] = rig.incidents()
    for n in range(4):
        rig.now += STEP
        rig.down(f"different error {n}")
        rig.eng.tick()
    assert rig.events(i.id) == ["opened"]  # throttled
    for n in range(80):
        rig.now += STEP
        rig.down("final error")
        rig.eng.tick()
    ev = rig.events(i.id)
    assert ev.count("updated") >= 1 and ev.count("opened") == 1


def test_a_removed_camera_keeps_its_incident_history(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    [i] = rig.incidents()
    with dbm.session_factory(system=True) as s:
        s.delete(s.get(Camera, rig.cam_id))
        s.commit()
    [j] = rig.incidents()
    assert j.id == i.id and j.camera_id is None and "IP-1" in j.subject_label and rig.events(i.id) == ["opened"]


def test_the_engine_thread_only_runs_when_enabled(client, monkeypatch):
    eng = incidents.Engine()
    monkeypatch.setattr(settings, "incidents_enabled", False)
    eng.start()
    assert eng._thread is None
    monkeypatch.setattr(settings, "incidents_enabled", True)
    monkeypatch.setattr(settings, "incident_poll_s", 0.05)
    eng.start()
    try:
        assert eng._thread.is_alive()
    finally:
        eng.stop()
    assert not eng._thread.is_alive()


def test_a_failing_check_is_counted_and_does_not_stop_the_engine(rig, monkeypatch):
    calls = []

    def boom(cam):
        calls.append(cam.id)
        raise RuntimeError("probe failed")
    monkeypatch.setattr(rig.eng, "camera_sample", boom)
    rig.run(20, "up")
    assert rig.eng.errors >= 1 and calls


# ---------------------------------------------------------------- API
def test_api_lists_open_and_closed_incidents_with_their_events(rig, client):
    rig.run(10, "up")
    rig.run(40, "down")
    st = client.get("/api/health-incidents/status").json()
    assert st["mode"] == "observe_only" and st["sends_notifications"] is False and st["open_total"] == 1 and st["open_by_kind"] == {"camera_disconnected": 1}
    [row] = client.get("/api/health-incidents").json()
    assert row["state"] == "open" and row["kind_label"] == "Camera disconnected" and row["subject"].startswith("IP-1") and row["notification_sent"] is False
    one = client.get(f"/api/health-incidents/{row['id']}").json()
    assert [e["event"] for e in one["events"]] == ["opened"] and one["events"][0]["ts"]
    assert client.get("/api/health-incidents?state=closed").json() == []
    rig.run(10, "up")
    rig.run(200, "up")
    assert client.get("/api/health-incidents?state=open").json() == []
    assert [x["state"] for x in client.get("/api/health-incidents?state=closed").json()] == ["closed"]
    assert len(client.get("/api/health-incidents?state=all&kind=camera_disconnected").json()) == 1
    assert client.get(f"/api/health-incidents?state=all&camera_id={rig.cam_id}").json()[0]["camera_id"] == rig.cam_id
    assert client.get("/api/health-incidents?state=bogus").status_code == 422
    assert client.get("/api/health-incidents/99999").status_code == 404


def test_api_requires_a_signed_in_user_and_is_tenant_isolated(rig, client):
    rig.run(10, "up")
    rig.run(40, "down")
    anon = TestClient(app)
    assert anon.get("/api/health-incidents").status_code in (401, 403)
    assert anon.get("/api/health-incidents/status").status_code in (401, 403)
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert len(rev.get("/api/health-incidents").json()) == 1  # camera health is already visible to reviewers
    with dbm.session_factory(system=True) as s:
        s.add(dbm.Organization(id=2, name="Other org"))
        s.commit()
    b = TestClient(app)
    sign_in_as(b, "b-admin", "org_admin", 2)
    assert b.get("/api/health-incidents?state=all").json() == []
    i = rig.incidents()[0]
    assert b.get(f"/api/health-incidents/{i.id}").status_code == 404
    assert b.get("/api/health-incidents/status").json()["open_total"] == 0


# ---------------------------------------------------------------- default safety
def test_the_engine_is_off_unless_switched_on_in_the_configuration(monkeypatch):
    from app.config import Settings
    monkeypatch.delenv("HEALTH_INCIDENTS_ENABLED", raising=False)
    assert Settings().incidents_enabled is False  # a restart with the current .env starts nothing
    for off in ("", "false", "False", "0", "no", "off", "yes-please", "truee"):
        monkeypatch.setenv("HEALTH_INCIDENTS_ENABLED", off)
        assert Settings().incidents_enabled is False, off  # anything but an explicit "true" stays off
    for on in ("true", "True", " TRUE "):
        monkeypatch.setenv("HEALTH_INCIDENTS_ENABLED", on)
        assert Settings().incidents_enabled is True, on


def test_starting_with_the_default_configuration_starts_no_thread_and_writes_nothing(client, monkeypatch):
    from app.config import Settings
    monkeypatch.delenv("HEALTH_INCIDENTS_ENABLED", raising=False)
    monkeypatch.setattr(settings, "incidents_enabled", Settings().incidents_enabled)  # exactly what a start with an unchanged .env sees
    with dbm.session_factory(system=True) as s:
        before = (len(s.scalars(select(HealthIncident)).all()), len(s.scalars(select(AuditLog)).all()))
    eng = incidents.Engine()
    eng.start()  # what the server's startup does
    assert eng._thread is None and eng.started_at is None
    assert eng.status()["enabled"] is False and eng.status()["running"] is False and eng.status()["sends_notifications"] is False
    with dbm.session_factory(system=True) as s:
        assert (len(s.scalars(select(HealthIncident)).all()), len(s.scalars(select(AuditLog)).all())) == before
    body = client.get("/api/health-incidents/status").json()
    assert body["enabled"] is False and body["running"] is False  # the screen says so


# ================================================================ recorder -> camera correlation
NVR_HOST = "10.0.0.5"


class NvrRig(Rig):
    """The Rig plus one recorder and four cameras whose streams are on it (NV-1..NV-4); IP-1 stays an independent camera on another host."""

    def __init__(self, monkeypatch, org=1):
        super().__init__(monkeypatch)
        self.recorder_down = False
        self.eng.recorder_probe = lambda d: incidents.Sample(True, f"no answer from {d.host}") if self.recorder_down else incidents.Sample(False)
        with dbm.session_factory(org_id=org) as s:
            d = NvrDevice(name="Main NVR", host=NVR_HOST, port=554, http_port=80, username="admin", password_enc=crypto.encrypt_text("nvr-secret"), enabled=True, status="online")
            s.add(d)
            br = s.scalars(select(dbm.Branch)).first()
            self.nv_ids = []
            for n in range(1, 5):
                c = Camera(code=f"NV-{n}", name="x", branch_id=br.id, source_type="ip", status="online",
                           source_url_enc=crypto.encrypt_text(f"rtsp://admin:pw@{NVR_HOST}:554/cam/realmonitor?channel={n}&subtype=0"))
                s.add(c)
                s.flush()
                self.nv_ids.append(c.id)
            s.commit()
            self.nvr_id = d.id
        self.state = {cid: "up" for cid in [self.cam_id, *self.nv_ids]}
        self.trs = {cid: health.get_tracker(cid) for cid in self.state}

    def go(self, seconds, eng=None, extra=None):
        for _ in range(int(seconds / STEP)):
            self.now += STEP
            for cid, st in self.state.items():
                tr = self.trs[cid]
                if st == "up":
                    tr.connected, tr.reconnecting, tr.last_frame_at = True, False, self.wall()
                    tr.last_connected_at = tr.last_connected_at or self.wall()
                else:
                    tr.connected, tr.reconnecting, tr.last_error, tr.last_error_at = False, True, "Connection timed out", self.wall()
            if extra:
                extra()
            (eng or self.eng).tick()

    def set(self, ids, st):
        for cid in ids:
            self.state[cid] = st

    def by_subject(self):
        with dbm.session_factory(system=True) as s:
            return {r.subject_label.split()[0]: r for r in s.scalars(select(HealthIncident).order_by(HealthIncident.id))}

    def nvr_incident(self):
        return self.incidents(incidents.NVR_DOWN)[0]

    def children(self):
        p = self.nvr_incident()
        with dbm.session_factory(system=True) as s:
            return s.scalars(select(HealthIncident).where(HealthIncident.parent_incident_id == p.id).order_by(HealthIncident.id)).all()


@pytest.fixture
def nrig(client, monkeypatch):
    return NvrRig(monkeypatch)


def outage(nrig, seconds=200):
    nrig.recorder_down = True
    nrig.set(nrig.nv_ids, "down")
    nrig.go(seconds)


def events_of(iid):
    with dbm.session_factory(system=True) as s:
        return s.scalars(select(HealthIncidentEvent).where(HealthIncidentEvent.incident_id == iid).order_by(HealthIncidentEvent.id)).all()


def test_one_recorder_outage_affecting_four_cameras_is_one_root_cause(nrig, client):
    nrig.go(20)
    outage(nrig)
    parent = nrig.nvr_incident()
    kids = nrig.children()
    assert len(nrig.incidents()) == 5 and sorted(k.subject_label.split()[0] for k in kids) == ["NV-1", "NV-2", "NV-3", "NV-4"]
    assert all(k.parent_incident_id == parent.id and k.kind == incidents.CAMERA_DOWN and k.closed_at is None for k in kids)
    assert parent.parent_incident_id is None
    st = client.get("/api/health-incidents/status").json()
    assert (st["open_total"], st["open_raw_total"], st["correlated_cameras"]) == (1, 5, 4) and st["open_by_kind"] == {"nvr_unreachable": 1}
    d = client.get(f"/api/health-incidents/{parent.id}").json()
    assert d["affected_camera_count"] == 4 and [c["subject"].split()[0] for c in d["affected_cameras"]] == ["NV-1", "NV-2", "NV-3", "NV-4"]
    assert d["covered_by_parent"] is False and d["parent_id"] is None
    assert any(e["event"] == "updated" and "4 camera(s) affected" in e["detail"] for e in d["events"])
    c = client.get(f"/api/health-incidents/{kids[0].id}").json()
    assert c["parent_id"] == parent.id and c["covered_by_parent"] is True and c["parent_subject"] == "Main NVR"
    assert [e["event"] for e in c["events"]] == ["opened", "updated"] and "caused by recorder outage" in c["events"][1]["detail"]  # its own lifecycle is intact


def test_the_recorder_outage_is_confirmed_after_the_camera_incidents_already_opened(nrig):
    nrig.go(10)
    outage(nrig, 60)  # cameras are past their 30 s grace, the recorder (90 s) is not
    assert len(nrig.incidents(incidents.CAMERA_DOWN)) == 4 and nrig.incidents(incidents.NVR_DOWN) == []
    assert all(i.parent_incident_id is None for i in nrig.incidents())  # independent until the outage is confirmed
    nrig.go(60)
    p = nrig.nvr_incident()
    assert len(nrig.children()) == 4 and p.state == "open"
    assert all(k.id < p.id for k in nrig.children())  # they were opened first and attached afterwards, history kept
    assert "IP-1" not in nrig.by_subject()


def test_a_camera_incident_that_opens_after_the_recorder_outage_is_attached(nrig):
    nrig.go(10)
    nrig.recorder_down = True
    nrig.go(120)  # the recorder alone is down; the streams still deliver
    p = nrig.nvr_incident()
    assert nrig.children() == []
    nrig.set(nrig.nv_ids[:2], "down")
    nrig.go(60)
    assert sorted(k.subject_label.split()[0] for k in nrig.children()) == ["NV-1", "NV-2"] and nrig.nvr_incident().id == p.id
    nrig.set(nrig.nv_ids[2:], "down")
    nrig.go(60)
    assert len(nrig.children()) == 4


def test_independent_camera_failures_stay_independent(nrig, client):
    nrig.go(10)
    nrig.set([nrig.nv_ids[0]], "down")  # one camera on the recorder fails while the recorder answers
    nrig.set([nrig.cam_id], "down")      # and a camera on another host
    nrig.go(80)
    rows = nrig.incidents()
    assert len(rows) == 2 and all(i.parent_incident_id is None for i in rows) and nrig.incidents(incidents.NVR_DOWN) == []
    assert client.get("/api/health-incidents/status").json()["open_total"] == 2
    nrig.go(300)  # NV-1 is now down for much longer than the correlation window
    nrig.recorder_down = True
    nrig.set(nrig.nv_ids[1:], "down")
    nrig.go(200)
    by = nrig.by_subject()
    assert by["IP-1"].parent_incident_id is None      # another host: not part of it
    assert by["NV-1"].parent_incident_id is None      # down since long before the outage: its own fault
    assert sorted(k.subject_label.split()[0] for k in nrig.children()) == ["NV-2", "NV-3", "NV-4"]
    st = client.get("/api/health-incidents/status").json()
    assert (st["open_total"], st["open_raw_total"], st["correlated_cameras"]) == (3, 6, 3)  # the outage, IP-1 and NV-1


def test_cameras_recover_before_the_recorder_incident_closes(nrig, client):
    nrig.go(10)
    outage(nrig)
    p = nrig.nvr_incident()
    nrig.set(nrig.nv_ids, "up")  # the streams come back while the recorder check still fails
    nrig.go(170)
    kids = nrig.children()
    assert all(k.state == "closed" and k.parent_incident_id == p.id for k in kids)  # link and history kept after closing
    assert nrig.nvr_incident().closed_at is None
    st = client.get("/api/health-incidents/status").json()
    assert (st["open_total"], st["open_raw_total"], st["correlated_cameras"]) == (1, 1, 0)
    nrig.recorder_down = False
    nrig.go(170)
    assert nrig.nvr_incident().state == "closed"
    assert all(i.state == "closed" for i in nrig.incidents()) and client.get("/api/health-incidents/status").json()["open_total"] == 0
    assert [e.event for e in events_of(kids[0].id)] == ["opened", "updated", "recovered", "closed"]


def test_the_recorder_recovers_before_its_cameras_do(nrig, client):
    nrig.go(10)
    outage(nrig)
    p = nrig.nvr_incident()
    nrig.recorder_down = False  # the recorder answers again, the four streams are still down
    nrig.go(30)
    assert nrig.nvr_incident().state == "recovering"
    kid = nrig.children()[0]
    assert any("recovered" in e.detail for e in events_of(kid.id))  # the camera incident is told, its history grows
    st = client.get("/api/health-incidents/status").json()
    assert (st["open_total"], st["open_raw_total"]) == (1, 5)  # still one outage until it is closed
    nrig.go(130)
    assert nrig.nvr_incident().state == "closed"
    assert any("now counts on its own" in e.detail for e in events_of(kid.id))
    st = client.get("/api/health-incidents/status").json()
    assert (st["open_total"], st["open_raw_total"], st["correlated_cameras"]) == (4, 4, 0)  # the cameras still down count themselves now
    assert all(k.parent_incident_id == p.id and k.closed_at is None for k in nrig.children())  # still linked in history
    nrig.set(nrig.nv_ids, "up")
    nrig.go(170)
    assert all(i.state == "closed" for i in nrig.incidents())


def test_a_recorder_that_restarts_during_an_open_incident_keeps_one_outage_and_its_links(nrig):
    nrig.go(10)
    outage(nrig)
    p = nrig.nvr_incident()
    ids_before = [k.id for k in nrig.children()]
    assert len(ids_before) == 4 and all(k.parent_incident_id == p.id for k in nrig.children())  # exactly four camera incidents are linked BEFORE the restart
    nrig.recorder_down = False  # it comes back for a short while ...
    nrig.set(nrig.nv_ids, "up")
    nrig.go(30)
    assert nrig.nvr_incident().state == "recovering"
    nrig.recorder_down = True   # ... and goes down again (a reboot loop)
    nrig.set(nrig.nv_ids, "down")
    nrig.go(120)
    p2 = nrig.nvr_incident()
    assert p2.id == p.id and p2.state == "open" and p2.flap_count == 1 and len(nrig.incidents(incidents.NVR_DOWN)) == 1
    kids = nrig.children()
    assert len(kids) == 4 and [k.id for k in kids] == ids_before and all(k.parent_incident_id == p.id for k in kids)  # the same four, nothing duplicated or lost
    assert len(nrig.incidents(incidents.CAMERA_DOWN)) == 4 and sum(1 for i in nrig.incidents() if i.parent_incident_id is not None) == 4


def test_a_server_restart_during_an_outage_keeps_the_links_and_attaches_new_cameras(nrig):
    nrig.go(10)
    nrig.recorder_down = True
    nrig.set(nrig.nv_ids[:3], "down")
    nrig.go(150)
    p = nrig.nvr_incident()
    assert len(nrig.children()) == 3
    again = incidents.Engine()  # restart: no memory, everything comes from the database
    again.recorder_probe = nrig.eng.recorder_probe
    nrig.go(40, eng=again)
    assert len(nrig.children()) == 3 and nrig.nvr_incident().id == p.id
    nrig.set(nrig.nv_ids[3:], "down")
    nrig.go(60, eng=again)
    assert len(nrig.children()) == 4 and len(nrig.incidents(incidents.NVR_DOWN)) == 1


def test_headline_counts_never_count_an_outage_twice(nrig, client):
    nrig.go(10)
    outage(nrig)
    rows = client.get("/api/health-incidents?state=open").json()
    assert len(rows) == 5  # every individual incident stays visible ...
    roots = [r for r in rows if not r["covered_by_parent"]]
    assert len(roots) == 1 and roots[0]["kind"] == "nvr_unreachable" and roots[0]["affected_camera_count"] == 4  # ... but only one is a root cause
    st = client.get("/api/health-incidents/status").json()
    assert st["open_total"] == len(roots) and st["open_raw_total"] == 5 and st["correlated_cameras"] == 4
    assert sum(st["open_by_kind"].values()) == st["open_total"]


def test_correlation_never_crosses_organisations(nrig, client):
    with dbm.session_factory(system=True) as s:
        s.add(dbm.Organization(id=2, name="Other org"))
        s.commit()
    with dbm.session_factory(org_id=2) as s:  # organisation B has a recorder and cameras at the SAME addresses
        br = dbm.Branch(name="B-Branch", city="B-City")
        s.add(br)
        s.flush()
        s.add(NvrDevice(name="B NVR", host=NVR_HOST, port=554, http_port=80, username="admin", password_enc=crypto.encrypt_text("x"), enabled=True, status="online"))
        for n in range(1, 3):
            s.add(Camera(code=f"B-{n}", name="x", branch_id=br.id, source_type="ip", status="online",
                         source_url_enc=crypto.encrypt_text(f"rtsp://admin:pw@{NVR_HOST}:554/cam/realmonitor?channel={n}&subtype=0")))
        s.commit()
    with dbm.session_factory(system=True) as s:
        b_ids = [c.id for c in s.scalars(select(Camera).where(Camera.organization_id == 2))]
    b_trs = {cid: health.get_tracker(cid) for cid in b_ids}
    nrig.go(10)
    nrig.recorder_down = True
    nrig.eng.recorder_probe = lambda d: incidents.Sample(True, "no answer") if d.name == "Main NVR" else incidents.Sample(False)  # only A's recorder is down
    nrig.set(nrig.nv_ids, "down")

    def b_cameras_fail():
        for tr in b_trs.values():
            tr.connected, tr.reconnecting, tr.last_error, tr.last_error_at = False, True, "Connection timed out", nrig.wall()
    nrig.go(200, extra=b_cameras_fail)
    with dbm.session_factory(system=True) as s:
        a_parent = s.scalars(select(HealthIncident).where(HealthIncident.kind == incidents.NVR_DOWN)).one()
        b_inc = s.scalars(select(HealthIncident).where(HealthIncident.camera_id.in_(b_ids))).all()
        a_kids = s.scalars(select(HealthIncident).where(HealthIncident.parent_incident_id == a_parent.id)).all()
        a_dev = s.get(NvrDevice, nrig.nvr_id)
        assert incidents.recorder_camera_ids(s, a_dev) == set(nrig.nv_ids)  # B's cameras at the same address are not A's recorder's cameras
    assert a_parent.organization_id == 1 and len(a_kids) == 4 and all(k.organization_id == 1 for k in a_kids)
    assert len(b_inc) == 2 and all(b.parent_incident_id is None and b.organization_id == 2 for b in b_inc)  # B's cameras never joined A's outage
    b = TestClient(app)
    sign_in_as(b, "b-admin", "org_admin", 2)
    bs = b.get("/api/health-incidents/status").json()
    assert (bs["open_total"], bs["open_raw_total"], bs["correlated_cameras"]) == (2, 2, 0)
    assert all(r["parent_id"] is None for r in b.get("/api/health-incidents?state=all").json())
    assert b.get(f"/api/health-incidents/{a_parent.id}").status_code == 404
    with dbm.session_factory(system=True) as s:  # and the engine refuses to link across organisations even when asked to
        assert nrig.eng.link(s, s.get(HealthIncident, a_parent.id), s.get(HealthIncident, b_inc[0].id)) is False
        assert s.get(HealthIncident, b_inc[0].id).parent_incident_id is None


def test_links_are_one_parent_one_level_and_never_self(nrig):
    nrig.go(10)
    outage(nrig)
    p, kid = nrig.nvr_incident(), nrig.children()[0]
    with dbm.session_factory(system=True) as s:
        p, kid = s.get(HealthIncident, p.id), s.get(HealthIncident, kid.id)
        assert nrig.eng.link(s, p, kid) is False   # already linked: no second link
        assert nrig.eng.link(s, kid, p) is False   # a camera incident is never a parent
        assert nrig.eng.link(s, p, p) is False     # never its own parent
        s.add(HealthIncident(organization_id=1, kind=incidents.CAMERA_UNSTABLE, subject_key="camera:99999", state="open"))
        s.commit()
        unstable = s.scalars(select(HealthIncident).where(HealthIncident.kind == incidents.CAMERA_UNSTABLE)).first()
        assert nrig.eng.link(s, p, unstable) is False  # only disconnection incidents belong to an outage
        kid.parent_incident_id = kid.id                # the database refuses a row that is its own parent
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
    assert len(nrig.children()) == 4


def test_camera_health_records_are_untouched_and_the_audit_trail_shows_the_links(nrig):
    def fp():
        with dbm.session_factory(system=True) as s:
            return [hashlib.sha256(json.dumps([list(map(str, r)) for r in s.execute(text(f"SELECT * FROM {t} ORDER BY 1")).fetchall()]).encode()).hexdigest()
                    for t in ("cameras", "camera_health", "camera_health_buckets", "nvr_devices", "camera_group_members", "students", "face_templates")]
    before = fp()
    nrig.go(10)
    outage(nrig)
    nrig.recorder_down = False
    nrig.set(nrig.nv_ids, "up")
    nrig.go(400)
    assert fp() == before  # correlation reads health; it never rewrites or removes any record, mapping or camera
    p = nrig.nvr_incident()
    assert p.state == "closed"
    kids = nrig.children()
    assert len(kids) == 4 and all(k.state == "closed" and k.parent_incident_id == p.id for k in kids)  # exactly four were linked, and the links outlive the closing
    with dbm.session_factory(org_id=1) as s:
        acts = [a.action for a in s.scalars(select(AuditLog).where(AuditLog.action.like("health incident #%")))]
    assert sum(1 for a in acts if " linked to #" in a) == 4
    for k in kids:
        assert f"health incident #{k.id} linked to #{p.id}" in acts and f"health incident #{k.id} closed" in acts
    assert f"health incident #{p.id} opened" in acts and f"health incident #{p.id} closed" in acts


def test_nothing_is_sent_by_correlation(nrig, monkeypatch):
    sent = []
    from app import notify
    for name in ("send_sms", "send_email", "smtp_send", "send_alert_email"):
        if hasattr(notify, name):
            monkeypatch.setattr(notify, name, lambda *a, **k: sent.append(a))
    with dbm.session_factory(system=True) as s:
        logs_before = len(s.scalars(select(NotificationLog)).all())
    nrig.go(10)
    outage(nrig)
    nrig.recorder_down = False
    nrig.set(nrig.nv_ids, "up")
    nrig.go(300)
    assert len(nrig.children()) == 4  # the correlated path really ran
    assert sent == []
    with dbm.session_factory(system=True) as s:
        assert len(s.scalars(select(NotificationLog)).all()) == logs_before
    assert all(i.mode == "observe_only" for i in nrig.incidents())


def test_the_correlation_window_is_configurable():
    from app.config import Settings
    assert Settings().incident_correlation_window_s == 180


# ================================================================ timers follow a monotonic clock; stored and shown times follow the wall clock
def test_the_defaults_are_the_real_monotonic_and_wall_clocks():
    import time
    assert incidents.mono is time.monotonic and incidents.clock is time.time


def test_a_system_time_step_forward_does_not_turn_a_short_drop_into_an_incident(rig):
    rig.run(10, "up")
    rig.run(15, "down")
    rig.wall_offset += 3600  # the system clock is corrected by an hour while the camera is down
    rig.run(5, "down")       # 20 s down in real (monotonic) time: still inside the 30 s grace
    rig.run(60, "up")
    assert rig.incidents() == []


def test_a_system_time_step_backward_does_not_hold_an_incident_back(rig):
    rig.run(10, "up")
    rig.run(20, "down")
    rig.wall_offset -= 3600
    rig.run(20, "down")  # 40 s down in real time
    [i] = rig.incidents()
    assert i.state == "open"


def test_a_real_outage_opens_at_the_right_moment_whatever_the_wall_clock_does_and_is_stamped_with_the_wall_clock(rig, client):
    rig.run(10, "up")
    rig.run(20, "down")  # down from the first of these ticks; the 30 s grace ends 30 s of real time after it
    rig.wall_offset += 3600
    rig.run(10, "down")
    assert rig.incidents() == []  # 25 s so far: a one-hour jump of the wall clock must not complete the grace period
    rig.run(5, "down")            # 30 s of real time: opens on this tick, not one tick earlier
    [i] = rig.incidents()
    assert i.opened_at == health._dt(rig.wall())  # the stored time is the wall clock at that moment, after the step
    assert client.get(f"/api/health-incidents/{i.id}").json()["opened_at"] == i.opened_at.isoformat() + "Z"  # and that is what the API shows
    assert rig.events(i.id) == ["opened"] and events_of(i.id)[0].ts == i.opened_at


def test_recovery_and_closure_timers_ignore_a_time_step(rig):
    rig.run(10, "up")
    rig.run(40, "down")
    rig.run(10, "up")
    rig.wall_offset += 3600
    rig.run(5, "up")  # 15 s healthy of the 20 s needed: a one-hour jump must not complete it
    assert rig.incidents()[0].state == "open"
    rig.run(10, "up")
    assert rig.incidents()[0].state == "recovering"
    rig.run(100, "up")
    rig.wall_offset -= 7200  # and a step back must not delay the close either
    rig.run(5, "up")
    assert rig.incidents()[0].state == "recovering"  # 125 s into the 140 s needed
    rig.run(20, "up")
    assert rig.incidents()[0].state == "closed"
    inc = rig.incidents()[0]
    assert inc.opened_at < inc.recovered_at  # stored wall times are what they were when written; a step changes them, as the wall clock itself changed


def test_the_warm_up_and_the_flap_window_are_measured_in_real_time(rig, monkeypatch):
    monkeypatch.setattr(settings, "incident_warmup_s", 60)
    eng = incidents.Engine()
    eng.recorder_probe = rig.eng.recorder_probe
    rig.run(30, "down", eng=eng)
    rig.wall_offset += 3600  # must not end the warm-up early
    rig.run(30, "down", eng=eng)   # 60 s since the start: judging begins now, the grace period starts here
    assert rig.incidents() == []
    rig.run(25, "down", eng=eng)
    assert rig.incidents() == []
    rig.run(10, "down", eng=eng)
    assert len(rig.incidents(incidents.CAMERA_DOWN)) == 1
    # flap window: three reconnects over 3 minutes of real time are still unstable after the wall clock jumps an hour
    monkeypatch.setattr(settings, "incident_warmup_s", 0)
    rig.run(20, "up")
    for _ in range(3):
        rig.reconnect()
        rig.run(60, "up")
    assert len(rig.incidents(incidents.CAMERA_UNSTABLE)) == 1
    rig.wall_offset += 3600
    rig.reconnect()
    rig.run(10, "up")
    assert len(rig.incidents(incidents.CAMERA_UNSTABLE)) == 1 and rig.incidents(incidents.CAMERA_UNSTABLE)[0].state == "open"


def test_the_last_check_shown_is_the_wall_clock(rig):
    rig.run(10, "up")
    rig.wall_offset += 3600
    rig.run(5, "up")
    assert rig.eng.status()["last_check"] == health.iso(rig.wall())


# ================================================================ SQLite self-parent protection in every creation and upgrade path (no table is rebuilt)
import os as _os
import sqlite3 as _sqlite3
from pathlib import Path as _Path

from alembic import command as _command
from alembic.config import Config as _Config

_BACKEND = _Path(__file__).parents[1]
_GUARDS = {"trg_health_incident_no_self_parent_ins", "trg_health_incident_no_self_parent_upd"}


def _alembic(path, target, monkeypatch, down=False):
    monkeypatch.setattr(settings, "database_path", path)
    monkeypatch.setattr(settings, "database_url", "")
    cwd = _os.getcwd()
    _os.chdir(_BACKEND)
    try:
        (_command.downgrade if down else _command.upgrade)(_Config(str(_BACKEND / "alembic.ini")), target)
    finally:
        _os.chdir(cwd)


def _start_app_on(path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", path)
    monkeypatch.setattr(settings, "database_url", "")
    monkeypatch.setattr(dbm, "_engine", None)
    dbm.init_engine()


def _triggers(path):
    c = _sqlite3.connect(path)
    try:
        return {r[0] for r in c.execute("select name from sqlite_master where type='trigger' and tbl_name='health_incidents'")}
    finally:
        c.close()


def _seed(path):
    """Two organisations' worth of ordinary rows, including a linked pair, written the way the application writes them."""
    c = _sqlite3.connect(path)
    c.execute("insert or ignore into organizations(id,name,status,created_at) values (1,'A','active',CURRENT_TIMESTAMP)")
    cols = "kind,subject_key,subject_label,state,opened_at,flap_count,summary,mode,would_notify_count,organization_id"
    for i, (kind, key) in enumerate((("nvr_unreachable", "nvr:1"), ("camera_disconnected", "camera:1"), ("camera_disconnected", "camera:2")), start=1):
        c.execute(f"insert into health_incidents(id,{cols}) values (?,?,?,?, 'open',CURRENT_TIMESTAMP,0,'s','observe_only',0,1)", (i, kind, key, key))
    c.execute("update health_incidents set parent_incident_id=1 where id in (2,3)")
    c.execute("insert into health_incident_events(incident_id,ts,event,detail,organization_id) values (2,CURRENT_TIMESTAMP,'opened','x',1)")
    c.commit()
    c.close()


def _fingerprint(path):
    c = _sqlite3.connect(path)
    try:
        out = {}
        for (t,) in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' and name <> 'alembic_version' order by name").fetchall():
            out[t] = hashlib.sha256(repr(c.execute(f'select * from "{t}" order by 1').fetchall()).encode()).hexdigest()
        return out
    finally:
        c.close()


def _assert_self_parent_refused(path):
    c = _sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys=ON")
    before = c.execute("select count(*), sum(coalesce(parent_incident_id,0)) from health_incidents").fetchone()
    cols = "kind,subject_key,subject_label,state,opened_at,flap_count,summary,mode,would_notify_count,organization_id"
    attempts = [
        ("update health_incidents set parent_incident_id=1 where id=1", ()),                                                  # an existing row made its own parent
        ("update health_incidents set parent_incident_id=2 where id=2", ()),
        (f"insert into health_incidents(id,parent_incident_id,{cols}) values (50,50,'camera_disconnected','camera:50','x','open',CURRENT_TIMESTAMP,0,'s','observe_only',0,1)", ()),  # explicit id
        (f"insert into health_incidents(parent_incident_id,{cols}) values ((select max(id)+1 from health_incidents),'camera_disconnected','camera:51','x','open',CURRENT_TIMESTAMP,0,'s','observe_only',0,1)", ()),  # the id it is about to get
    ]
    for sql, args in attempts:
        with pytest.raises(_sqlite3.IntegrityError):
            c.execute(sql, args)
            c.commit()
        c.rollback()
    assert c.execute("select count(*), sum(coalesce(parent_incident_id,0)) from health_incidents").fetchone() == before  # nothing was changed by the refused statements
    c.execute("update health_incidents set parent_incident_id=1 where id=3")  # an ordinary link to ANOTHER row is still fine
    c.commit()
    c.close()


def test_self_parent_is_refused_in_a_database_created_by_the_application(tmp_path, monkeypatch):
    p = tmp_path / "new.db"
    _start_app_on(p, monkeypatch)
    assert _GUARDS <= _triggers(p)
    _seed(p)
    _assert_self_parent_refused(p)


def test_self_parent_is_refused_in_a_database_built_by_the_migrations(tmp_path, monkeypatch):
    p = tmp_path / "alembic.db"
    _alembic(p, "head", monkeypatch)
    assert _GUARDS <= _triggers(p)
    _seed(p)
    _assert_self_parent_refused(p)


def test_self_parent_is_refused_after_upgrading_a_populated_0021_database_and_nothing_is_rewritten(tmp_path, monkeypatch):
    p = tmp_path / "from0021.db"
    _alembic(p, "0021", monkeypatch)
    assert _triggers(p) == set()          # a 0021 file has no guard (SQLite cannot add the CHECK in place)
    _seed(p)
    before = _fingerprint(p)
    sql_before = _sqlite3.connect(p).execute("select name, sql from sqlite_master where type in ('table','index') order by name").fetchall()
    _alembic(p, "0022", monkeypatch)
    assert _GUARDS <= _triggers(p)
    assert _fingerprint(p) == before      # every row of every table is byte-for-byte the same
    assert _sqlite3.connect(p).execute("select name, sql from sqlite_master where type in ('table','index') order by name").fetchall() == sql_before  # no table or index was rebuilt
    _assert_self_parent_refused(p)
    after_refusals = _fingerprint(p)
    _alembic(p, "0021", monkeypatch, down=True)   # and it goes back cleanly, data intact
    assert _triggers(p) == set() and _fingerprint(p) == after_refusals
    _alembic(p, "head", monkeypatch)
    assert _GUARDS <= _triggers(p)


def test_self_parent_is_refused_after_an_in_place_upgrade_of_an_older_table(tmp_path, monkeypatch):
    p = tmp_path / "inplace.db"
    _alembic(p, "0020", monkeypatch)       # a table from before the parent column existed (the application upgrades such a file when it starts)
    c = _sqlite3.connect(p)
    assert "parent_incident_id" not in {r[1] for r in c.execute("pragma table_info(health_incidents)")}
    c.close()
    _start_app_on(p, monkeypatch)
    assert _GUARDS <= _triggers(p)
    _seed(p)
    _assert_self_parent_refused(p)


def test_the_application_and_the_migration_create_the_very_same_guard_and_each_is_harmless_after_the_other(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("m0022", _BACKEND / "migrations" / "versions" / "0022_incident_self_parent_guard.py")
    m0022 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m0022)
    p = tmp_path / "twice.db"
    _start_app_on(p, monkeypatch)
    _seed(p)
    before, ddl = _fingerprint(p), _sqlite3.connect(p).execute("select name, sql from sqlite_master where type='trigger' order by name").fetchall()
    _start_app_on(p, monkeypatch)                    # starting again changes nothing
    c = _sqlite3.connect(p)
    for sql in m0022.TRIGGERS.values():              # the migration's statements find the application's triggers already there
        c.execute(sql)
    c.commit()
    assert c.execute("select name, sql from sqlite_master where type='trigger' order by name").fetchall() == ddl  # the same text, so the two can never disagree
    c.close()
    assert _fingerprint(p) == before and _GUARDS <= _triggers(p)


def test_the_engine_never_writes_a_self_parent_even_with_the_guard_present(nrig):
    nrig.go(10)
    outage(nrig)
    with dbm.session_factory(system=True) as s:
        assert s.execute(text("select count(*) from health_incidents where parent_incident_id = id")).scalar() == 0
        if s.get_bind().dialect.name == "sqlite":  # PostgreSQL has a CHECK constraint instead (migration 0021)
            assert {r[0] for r in s.execute(text("select name from sqlite_master where type='trigger'"))} >= _GUARDS
