"""Incident SMS outbox (Phase 2a, DRY RUN): who is told, when, how often, and what is recorded. Nothing is ever sent: the only provider is a recorder of intentions,
and these tests use a scripted fake to drive retries. Time is simulated (monotonic and wall clocks), everything is synthetic."""
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import crypto, health, incidents, outbox
from app import db as dbm
from app.config import settings
from app.db import (AuditLog, Camera, CameraGroup, CameraGroupMember, HealthIncident, NotificationLog, NotificationOutbox, Officer, OfficerAssignment)
from app.main import app
from conftest import sign_in_as
from test_health_incidents import STEP, NvrRig, nrig, outage  # noqa: F401  (nrig is a fixture)

NUMBERS = {}


class FakeProvider:
    """A scripted provider for tests: each call takes the next scripted outcome (a Result, or an exception to raise); afterwards it accepts."""
    name = "fake"

    def __init__(self, script=None, delay=0.0):
        self.script, self.calls, self.lock, self.delay = list(script or []), [], threading.Lock(), delay

    def send(self, to, body, key):
        with self.lock:
            self.calls.append((key, to))
            step = self.script.pop(0) if self.script else outbox.Result("sent", f"msg-{len(self.calls)}", "accepted")
        if self.delay:
            time.sleep(self.delay)
        if isinstance(step, Exception):
            raise step
        return step


def make_officer(s, name, number, org=1, **kw):
    from app import groups
    o = Officer(full_name=name, designation="d", mobile_enc=crypto.encrypt_text(number), mobile_hash=groups.mobile_hash(number), active=kw.pop("active", True), **kw)
    o.organization_id = org
    s.add(o)
    s.flush()
    NUMBERS[o.id] = number
    return o


@pytest.fixture
def w(nrig, monkeypatch):
    """The recorder rig with people: group Gate (NV-1..4) with officers G1 (fault), G2 (inactive), G3 (no fault permission); group Yard (IP-1) with Y1 (fault) and Y2 (inactive);
    IT1 (IT Team) and S1 (Senior Officer). Mode dry_run, a fresh planner, a recording provider, and no way to reach the network."""
    monkeypatch.setattr(settings, "sms_incidents_mode", "dry_run")
    box = outbox.Outbox()
    monkeypatch.setattr(outbox, "box", box)
    monkeypatch.setattr(outbox, "provider", outbox.DryRunProvider())

    def no_network(*a, **k):
        raise AssertionError("the SMS outbox must not touch the network")
    import http.client
    import socket
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", no_network)
    ids = {}
    with dbm.session_factory(org_id=1) as s:
        gate, yard = CameraGroup(name="Gate"), CameraGroup(name="Yard")
        s.add_all([gate, yard])
        s.flush()
        for cid in nrig.nv_ids:
            s.add(CameraGroupMember(group_id=gate.id, camera_id=cid))
        s.add(CameraGroupMember(group_id=yard.id, camera_id=nrig.cam_id))
        people = {"G1": make_officer(s, "Gate One", "+252611000001"), "G2": make_officer(s, "Gate Inactive", "+252611000002", active=False),
                  "G3": make_officer(s, "Gate NoPerm", "+252611000003"), "Y1": make_officer(s, "Yard One", "+252611000004"),
                  "Y2": make_officer(s, "Yard Inactive", "+252611000005", active=False), "IT1": make_officer(s, "IT One", "+252611000006", is_it_team=True),
                  "S1": make_officer(s, "Senior One", "+252611000007", is_senior=True)}
        for key, grp, fault in (("G1", gate, True), ("G2", gate, True), ("G3", gate, False), ("Y1", yard, True), ("Y2", yard, True)):
            s.add(OfficerAssignment(officer_id=people[key].id, group_id=grp.id, receive_fault=fault))
        s.commit()
        ids = {k: v.id for k, v in people.items()}
    return SimpleNamespace(rig=nrig, box=box, ids=ids, names={v: k for k, v in ids.items()})


def play(w, seconds, eng=None, extra=None):
    """Advance the simulation; after every step let the sender work (as its thread would)."""
    for _ in range(int(seconds / STEP)):
        w.rig.go(STEP, eng=eng, extra=extra)
        w.box.process()


def rows(w=None, **f):
    with dbm.session_factory(system=True) as s:
        out = s.scalars(select(NotificationOutbox).order_by(NotificationOutbox.id)).all()
    for k, v in f.items():
        out = [r for r in out if (getattr(r, k) in v if isinstance(v, (tuple, list, set)) else getattr(r, k) == v)]
    return out


def who(w, rs):
    return sorted(w.names.get(r.officer_id, "?") for r in rs)


def audit_texts(org=1):
    with dbm.session_factory(org_id=org) as s:
        return [f"{a.action} | {a.detail}" for a in s.scalars(select(AuditLog).where(AuditLog.action.like("sms outbox%")))]


# ================================================================ off by default
def test_nothing_is_planned_when_the_mode_is_off(w, monkeypatch):
    monkeypatch.setattr(settings, "sms_incidents_mode", "off")
    w.rig.go(10)
    outage(w.rig)
    w.rig.set([w.rig.cam_id], "down")
    w.rig.go(1000)
    assert w.rig.incidents() and rows() == [] and audit_texts() == []  # incidents are recorded; no message is even planned
    assert w.box.process() == 0


def test_defaults_are_off_unknown_modes_count_as_off_and_live_modes_fail_closed_to_a_dry_run(monkeypatch):
    from app.config import Settings
    monkeypatch.delenv("INCIDENT_SMS_MODE", raising=False)
    monkeypatch.delenv("HEALTH_INCIDENTS_ENABLED", raising=False)
    assert Settings().sms_incidents_mode == "off" and Settings().incidents_enabled is False
    for m, expect in (("off", "off"), ("dry_run", "dry_run"), ("DRY_RUN", "dry_run"), ("live", "dry_run"), ("live_test", "dry_run"), ("on", "off"), ("true", "off"), ("", "off"), ("twilio", "off")):
        monkeypatch.setenv("INCIDENT_SMS_MODE", m)
        monkeypatch.setattr(settings, "sms_incidents_mode", Settings().sms_incidents_mode)
        assert outbox.mode() == expect, m
    s = Settings()
    assert (s.sms_hold_max_s, s.sms_escalate_after_s, s.sms_max_attempts) == (150, 900, 4)


# ================================================================ who is told
def test_a_camera_fault_goes_to_the_eligible_officers_of_its_group_only(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    rs = rows()
    assert who(w, rs) == ["Y1"]  # not the inactive officer, not the other group, not IT or Senior
    [r] = rs
    assert r.kind == "down" and r.role == "group" and r.status == "dry_run" and r.provider == "dry_run" and r.attempts == 1
    assert "Kamarada IP-1 Gate" in r.body and "Camera IP-1 Gate is down" in r.body and r.body.count("EAT") == 2  # Somali and English, local time
    assert not any(num in r.body or num in r.reason or num[1:] in r.body for num in NUMBERS.values())


def test_the_camera_message_shows_mogadishu_time_while_stored_times_stay_utc(w):
    assert outbox.local_time(datetime(2026, 11, 3, 9, 12)) == "03/11 12:12 EAT"
    assert outbox.local_time(datetime(2026, 12, 31, 22, 30)) == "01/01 01:30 EAT"  # across midnight
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    [r] = rows()
    inc = w.rig.incidents()[0]
    assert outbox.local_time(inc.opened_at) in r.body
    assert r.created_at is not None and r.created_at.tzinfo is None  # stored naive UTC like every other timestamp


def test_a_recorder_outage_goes_to_the_it_team_and_the_senior_officer_and_covers_its_cameras(w):
    w.rig.go(10)
    outage(w.rig, 0)
    play(w, 200)
    down = rows(kind="down")
    told = [r for r in down if r.status == "dry_run"]
    assert who(w, told) == ["IT1", "S1"] and all(r.incident_id == w.rig.nvr_incident().id for r in told)  # one recorder message each
    assert all("Main NVR" in r.body and "Cameras affected: 4" in r.body and "NV-1" in r.body for r in told)
    sup = [r for r in down if r.status == "suppressed"]
    assert len(sup) == 4 and who(w, sup) == ["G1"] * 4 and all("covered by recorder outage" in r.reason for r in sup)  # the camera officers were spared four messages
    assert len(down) == 6 and not [r for r in down if r.status in ("queued", "held")]


def test_unstable_cameras_go_to_the_it_team_only(w):
    w.rig.go(10)
    for _ in range(3):
        w.rig.reconnect()
        play(w, 30)
    rs = rows(kind="down")
    assert who(w, rs) == ["IT1"] and rs[0].role == "it" and "unstable" in rs[0].body and "3 reconnects" in rs[0].body


def test_an_inactive_recipient_is_never_told_even_if_it_changes_after_planning(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    w.rig.go(40)  # planned (queued), not yet sent
    [r] = rows()
    assert r.status == "queued"
    with dbm.session_factory(org_id=1) as s:
        s.get(Officer, w.ids["Y1"]).active = False
        s.commit()
    assert w.box.process() == 1
    [r] = rows()
    assert r.status == "cancelled" and "not an active officer" in r.reason


# ================================================================ holding and covering
def test_a_camera_on_a_suspect_recorder_is_held_then_released_if_the_recorder_is_fine(w):
    w.rig.go(10)
    w.rig.set(w.rig.nv_ids[:2], "down")  # two cameras of one recorder are down, the recorder itself answers
    play(w, 45)
    assert [r.status for r in rows()] == ["held", "held"] and who(w, rows()) == ["G1", "G1"]  # suspect: nobody is told yet
    assert all(r.hold_until is not None for r in rows())
    play(w, 60)
    assert [r.status for r in rows()] == ["held", "held"]  # still two cameras of one recorder: suspect, so still inside the hold
    play(w, 90)
    assert [r.status for r in rows()] == ["dry_run", "dry_run"]  # 150 s after they opened, with no outage confirmed: two independent camera faults, one message each


def test_the_hold_never_lasts_longer_than_the_maximum(w):
    w.rig.go(10)
    w.rig.recorder_down = True  # the recorder check fails but is never confirmed as an outage: grace is long
    monkey_grace = settings.incident_nvr_down_grace_s
    settings.incident_nvr_down_grace_s = 100000
    try:
        w.rig.set(w.rig.nv_ids[:1], "down")
        play(w, 100)
        assert [r.status for r in rows()] == ["held"]
        play(w, 100)
        assert [r.status for r in rows()] == ["dry_run"]  # 150 s after the incident opened, whatever the recorder is doing
    finally:
        settings.incident_nvr_down_grace_s = monkey_grace


def test_a_single_camera_on_a_healthy_recorder_is_not_held(w):
    w.rig.go(10)
    w.rig.set([w.rig.nv_ids[0]], "down")
    play(w, 45)
    assert [r.status for r in rows()] == ["dry_run"]


def test_held_messages_become_suppressed_when_the_recorder_outage_is_confirmed(w):
    w.rig.go(10)
    outage(w.rig, 0)
    play(w, 60)
    assert {r.status for r in rows() if r.kind == "down" and w.names.get(r.officer_id) == "G1"} == {"held"}
    play(w, 60)
    assert {r.status for r in rows(kind="down") if w.names.get(r.officer_id) == "G1"} == {"suppressed"}
    texts = " ".join(audit_texts())
    assert "planned as held" in texts and "suppressed" in texts


def test_a_camera_still_down_when_the_recorder_outage_closes_is_released_once(w):
    w.rig.go(10)
    outage(w.rig, 0)
    play(w, 200)
    assert len([r for r in rows(kind="down") if r.status == "suppressed"]) == 4
    w.rig.recorder_down = False  # the recorder is back, its four cameras are still down
    play(w, 220)
    g = rows(kind="down", officer_id=w.ids["G1"])
    assert len(g) == 4 and {r.status for r in g} == {"dry_run"}  # one message per camera, only now
    play(w, 60)
    assert len(rows(kind="down", officer_id=w.ids["G1"])) == 4  # and never again


# ================================================================ recovery
def test_recovery_is_sent_only_at_closure_and_only_to_those_who_were_told(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    w.rig.set([w.rig.cam_id], "up")
    play(w, 40)  # recovered (state recovering), not yet closed
    assert w.rig.incidents()[0].state == "recovering" and rows(kind="recovery") == []
    play(w, 130)
    rec = rows(kind="recovery")
    assert w.rig.incidents()[0].state == "closed" and who(w, rec) == ["Y1"] and rec[0].status == "dry_run"
    assert "Recovered" in rec[0].body and "Waa hagaagay" in rec[0].body
    play(w, 200)
    assert len(rows(kind="recovery")) == 1


def test_no_recovery_for_an_incident_nobody_was_told_about(w):
    with dbm.session_factory(org_id=1) as s:  # nobody can be told about IP-1
        for a in s.scalars(select(OfficerAssignment).where(OfficerAssignment.group_id == s.scalars(select(CameraGroup).where(CameraGroup.name == "Yard")).one().id)):
            s.delete(a)
        s.commit()
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    w.rig.set([w.rig.cam_id], "up")
    play(w, 200)
    assert w.rig.incidents()[0].state == "closed" and rows() == []
    assert any("no recipient" in t for t in audit_texts())  # and the gap is on record


def test_no_recovery_when_the_down_message_failed_or_was_cancelled(w, monkeypatch):
    monkeypatch.setattr(outbox, "provider", FakeProvider([outbox.Result("rejected", "", "number blocked")]))
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    assert [r.status for r in rows()] == ["failed"]
    w.rig.set([w.rig.cam_id], "up")
    play(w, 200)
    assert rows(kind="recovery") == []  # they were never told it was down


def test_a_covered_camera_gets_no_recovery_and_the_recorder_recovery_goes_to_it_and_senior(w):
    w.rig.go(10)
    outage(w.rig, 0)
    play(w, 200)
    w.rig.recorder_down = False
    w.rig.set(w.rig.nv_ids, "up")
    play(w, 220)
    rec = rows(kind="recovery")
    assert who(w, rec) == ["IT1", "S1"] and all("Main NVR" in r.body and "Cameras: NV-1" in r.body for r in rec)
    assert not [r for r in rows() if r.officer_id == w.ids["G1"] and r.status in ("dry_run", "sent")]  # the camera officer heard nothing at all


def test_a_flapping_incident_sends_one_down_and_one_recovery(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    w.rig.set([w.rig.cam_id], "up")
    play(w, 30)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    assert w.rig.incidents()[0].flap_count == 1
    w.rig.set([w.rig.cam_id], "up")
    play(w, 220)
    assert len(rows(kind="down", officer_id=w.ids["Y1"])) == 1 and len(rows(kind="recovery")) == 1


# ================================================================ escalation
def test_the_senior_officer_is_told_once_after_fifteen_minutes(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 860)
    assert rows(kind="escalation") == []
    play(w, 100)  # ~ 900 s since the incident opened
    esc = rows(kind="escalation")
    assert who(w, esc) == ["S1"] and esc[0].status == "dry_run" and "ESCALATION" in esc[0].body and "15 min" in esc[0].body
    play(w, 1500)
    assert len(rows(kind="escalation")) == 1  # once, not every minute


def test_no_escalation_for_cameras_inside_a_recorder_outage_or_for_resolved_incidents(w):
    w.rig.go(10)
    outage(w.rig, 0)
    play(w, 1000)
    esc = rows(kind="escalation")
    assert len(esc) == 1 and esc[0].incident_id == w.rig.nvr_incident().id  # the outage escalates, its four cameras do not
    # an incident that recovers before the 15 minutes never escalates
    w2 = w.rig
    w2.recorder_down = False
    w2.set(w2.nv_ids, "up")
    play(w, 300)
    w2.set([w2.cam_id], "down")
    play(w, 500)
    w2.set([w2.cam_id], "up")
    play(w, 700)
    assert len(rows(kind="escalation")) == 1


# ================================================================ no duplicates, ever
def test_planning_again_and_after_a_restart_never_adds_a_message(w):
    w.rig.go(10)
    outage(w.rig, 0)
    play(w, 220)
    before = [(r.dedupe_key, r.status) for r in rows()]
    play(w, 120)
    again = outbox.Outbox()  # the server restarted: no memory at all
    w.box = again
    outbox.box = again
    play(w, 120)
    assert [(r.dedupe_key, r.status) for r in rows()] == before
    assert len({r.dedupe_key for r in rows()}) == len(rows())


def test_the_database_refuses_the_same_message_twice(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    [r] = rows()
    with dbm.session_factory(system=True) as s:
        s.add(NotificationOutbox(organization_id=r.organization_id, incident_id=r.incident_id, officer_id=r.officer_id, kind="down", dedupe_key=r.dedupe_key, role="group"))
        with pytest.raises(IntegrityError):
            s.commit()


# ================================================================ retry safety
def one_queued_message(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    w.rig.go(40)
    [r] = rows()
    assert r.status == "queued"
    return r


def test_a_temporary_failure_is_retried_with_growing_waits_and_sent_exactly_once(w, monkeypatch):
    fake = FakeProvider([outbox.Result("retry", "", "timeout"), outbox.Result("retry", "", "timeout")])
    monkeypatch.setattr(outbox, "provider", fake)
    r = one_queued_message(w)
    w.box.process()
    [r] = rows()
    assert r.status == "queued" and r.attempts == 1 and "attempt 1 failed" in r.reason
    assert w.box.process() == 0 and len(fake.calls) == 1  # not due yet
    w.rig.now += 31
    w.box.process()
    [r] = rows()
    assert r.status == "queued" and r.attempts == 2
    w.rig.now += 60
    assert w.box.process() == 0 and len(fake.calls) == 2  # the second wait is longer (120 s)
    w.rig.now += 61
    assert w.box.process() == 1
    [r] = rows()
    assert r.status == "sent" and r.attempts == 3 and r.provider_message_id
    assert len({k for k, _ in fake.calls}) == 1 and len(fake.calls) == 3  # the same idempotency key every time
    w.rig.now += 1000
    w.box.process()
    assert len(fake.calls) == 3  # a sent message is never sent again


def test_a_permanent_refusal_is_final_and_a_number_is_never_in_the_record(w, monkeypatch):
    fake = FakeProvider([outbox.Result("rejected", "", "unroutable")])
    monkeypatch.setattr(outbox, "provider", fake)
    one_queued_message(w)
    w.box.process()
    [r] = rows()
    assert r.status == "failed" and "refused" in r.reason and r.attempts == 1
    w.rig.now += 5000
    w.box.process()
    assert len(fake.calls) == 1
    assert fake.calls[0][1] == NUMBERS[w.ids["Y1"]]  # the provider got the real number ...
    assert not any(NUMBERS[w.ids["Y1"]] in t for t in audit_texts()) and NUMBERS[w.ids["Y1"]] not in r.body + r.reason  # ... and nothing stored mentions it


def test_an_unclear_answer_is_never_resent(w, monkeypatch):
    for boom in (RuntimeError("socket reset"), outbox.Result("weird")):
        w.box.process()
        fake = FakeProvider([boom])
        monkeypatch.setattr(outbox, "provider", fake)
        with dbm.session_factory(system=True) as s:
            for r in s.scalars(select(NotificationOutbox)):
                s.delete(r)
            s.commit()
        w.rig.incidents()  # no-op; build a fresh queued row by hand
        with dbm.session_factory(system=True) as s:
            s.add(NotificationOutbox(organization_id=1, officer_id=w.ids["Y1"], recipient_label="Yard One", role="group", kind="down", dedupe_key=f"x:{type(boom).__name__}",
                                     body="b", status="queued", created_at=incidents._now_dt()))
            s.commit()
        w.box.process()
        [r] = rows()
        assert r.status == "unconfirmed" and "not re-sent" in r.reason
        w.rig.now += 5000
        w.box.process()
        assert len(fake.calls) == 1


def test_it_gives_up_after_the_maximum_number_of_attempts(w, monkeypatch):
    fake = FakeProvider([outbox.Result("retry", "", "timeout")] * 10)
    monkeypatch.setattr(outbox, "provider", fake)
    one_queued_message(w)
    for _ in range(8):
        w.rig.now += 700
        w.box.process()
    [r] = rows()
    assert r.status == "failed" and "gave up after 4 attempts" in r.reason and len(fake.calls) == 4


def test_two_senders_at_once_send_each_message_once(w, monkeypatch):
    fake = FakeProvider(delay=0.05)
    monkeypatch.setattr(outbox, "provider", fake)
    with dbm.session_factory(system=True) as s:
        for n in range(5):
            s.add(NotificationOutbox(organization_id=1, officer_id=w.ids["Y1"] if n % 2 else w.ids["G1"], recipient_label="x", role="group", kind="down", dedupe_key=f"c:{n}",
                                     body="b", status="queued", created_at=incidents._now_dt()))
        s.commit()
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    ts = [threading.Thread(target=w.box.process) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    keys = [k for k, _ in fake.calls]
    assert sorted(keys) == sorted(set(keys)) and len(keys) == 5
    assert {r.status for r in rows()} == {"sent"}


def test_an_interrupted_send_is_marked_unconfirmed_after_a_restart_and_queued_work_resumes(w):
    old = incidents._now_dt() - timedelta(hours=1)
    with dbm.session_factory(system=True) as s:
        s.add(NotificationOutbox(organization_id=1, officer_id=w.ids["Y1"], recipient_label="x", role="group", kind="down", dedupe_key="old", body="b", status="sending", updated_at=old, created_at=old))
        s.add(NotificationOutbox(organization_id=1, officer_id=w.ids["Y1"], recipient_label="x", role="group", kind="down", dedupe_key="fresh", body="b", status="sending",
                                 updated_at=incidents._now_dt(), created_at=incidents._now_dt()))
        s.add(NotificationOutbox(organization_id=1, officer_id=w.ids["Y1"], recipient_label="x", role="group", kind="down", dedupe_key="waiting", body="b", status="queued", created_at=old))
        s.commit()
    assert outbox.Outbox().recover_interrupted() == 1
    by = {r.dedupe_key: r for r in rows()}
    assert by["old"].status == "unconfirmed" and "not re-sent" in by["old"].reason and by["fresh"].status == "sending"
    outbox.Outbox().process()  # a new process picks up the queued row
    assert {r.dedupe_key: r.status for r in rows()}["waiting"] == "dry_run"


# ================================================================ rate limits
def synthetic(w, n, officer="Y1", prefix="r"):
    with dbm.session_factory(system=True) as s:
        for i in range(n):
            s.add(NotificationOutbox(organization_id=1, officer_id=w.ids[officer], recipient_label=officer, role="group", kind="down", dedupe_key=f"{prefix}:{i}", body="b", status="queued",
                                     created_at=incidents._now_dt()))
        s.commit()


def test_a_recipient_hourly_limit_defers_and_later_releases(w, monkeypatch):
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 2)
    monkeypatch.setattr(settings, "sms_rate_limit_expiry_s", 100000)
    synthetic(w, 5)
    w.box.process()
    st = [r.status for r in rows()]
    assert st.count("dry_run") == 2 and st.count("queued") == 3
    assert all("hourly limit" in r.reason for r in rows(status="queued"))
    w.rig.now += 90
    w.box.process()
    assert [r.status for r in rows()].count("dry_run") == 2  # still inside the hour
    w.rig.now += 3610
    w.box.process()
    assert [r.status for r in rows()].count("dry_run") == 4
    w.rig.now += 3610
    w.box.process()
    assert {r.status for r in rows()} == {"dry_run"}


def test_organisation_hourly_and_daily_limits_apply_to_everyone(w, monkeypatch):
    monkeypatch.setattr(settings, "sms_max_per_hour", 3)
    synthetic(w, 2, "Y1", "a")
    synthetic(w, 2, "G1", "b")
    w.box.process()
    assert [r.status for r in rows()].count("dry_run") == 3 and "organisation's hourly limit" in rows(status="queued")[0].reason
    monkeypatch.setattr(settings, "sms_max_per_hour", 100)
    monkeypatch.setattr(settings, "sms_max_per_day", 3)
    w.rig.now += 120
    w.box.process()
    assert [r.status for r in rows()].count("dry_run") == 3 and "daily limit" in rows(status="queued")[0].reason


def test_a_message_blocked_for_too_long_is_dropped_not_sent_late(w, monkeypatch):
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 1)
    monkeypatch.setattr(settings, "sms_rate_limit_expiry_s", 300)
    synthetic(w, 2)
    w.box.process()
    w.rig.now += 400
    w.box.process()
    last = rows()[-1]
    assert last.status == "rate_limited" and "dropped" in last.reason


# ================================================================ organisations
def test_roles_and_recipients_never_cross_organisations(w):
    with dbm.session_factory(system=True) as s:
        s.add(dbm.Organization(id=2, name="Other org"))
        s.commit()
    with dbm.session_factory(org_id=2) as s:
        br = dbm.Branch(name="B-Branch", city="B-City")
        s.add(br)
        s.flush()
        cam = Camera(code="B-1", name="B Gate", branch_id=br.id, source_type="ip", status="online", source_url_enc=crypto.encrypt_text("rtsp://admin:pw@10.9.9.9:554/ch1"))
        s.add(cam)
        grp = CameraGroup(name="BGate")
        s.add(grp)
        s.flush()
        s.add(CameraGroupMember(group_id=grp.id, camera_id=cam.id))
        bo = make_officer(s, "B Officer", "+252622000001", org=2)
        bit = make_officer(s, "B IT", "+252622000002", org=2, is_it_team=True)
        bsen = make_officer(s, "B Senior", "+252622000003", org=2, is_senior=True)
        s.add(OfficerAssignment(officer_id=bo.id, group_id=grp.id, receive_fault=True))
        s.commit()
        b_cam, b_ids = cam.id, {bo.id, bit.id, bsen.id}
    tr = health.get_tracker(b_cam)

    def b_down():
        tr.connected, tr.reconnecting, tr.last_error, tr.last_error_at = False, True, "Connection timed out", w.rig.wall()
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    for _ in range(int(60 / STEP)):
        w.rig.go(STEP, extra=b_down)
        w.box.process()
    rs = rows()
    mine = [r for r in rs if r.organization_id == 1]
    theirs = [r for r in rs if r.organization_id == 2]
    assert who(w, mine) == ["Y1"] and len(theirs) == 1 and theirs[0].officer_id == bo.id  # each organisation's incident reaches only its own officers
    assert theirs[0].officer_id in b_ids and all(r.officer_id not in b_ids for r in mine)
    with dbm.session_factory(org_id=1) as s:
        assert {o.id for o in w.box.role_officers(s, 1, senior=True, it=True)} == {w.ids["IT1"], w.ids["S1"]}
    b = TestClient(app)
    sign_in_as(b, "b-admin", "org_admin", 2)
    assert [x["recipient"] for x in b.get("/api/notification-outbox").json()] == ["B Officer"]
    assert b.get(f"/api/notification-outbox/{mine[0].id}").status_code == 404
    assert b.get("/api/notification-outbox/status").json()["total"] == 1


# ================================================================ audit, text safety, no network
def test_every_step_is_audited_without_phone_numbers_and_readable_through_the_api(w, client):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    w.rig.set([w.rig.cam_id], "up")
    play(w, 200)
    texts = audit_texts()
    assert any("planned as queued" in t for t in texts) and any("dry_run" in t for t in texts) and any("recovery" in t for t in texts)
    assert not any(n in t or n[1:] in t for t in texts for n in NUMBERS.values())
    [down] = rows(kind="down")
    d = client.get(f"/api/notification-outbox/{down.id}").json()
    assert d["status"] == "dry_run" and d["real_message_sent"] is False and [h["action"] for h in d["history"]] == [f"sms outbox #{down.id} planned as queued", f"sms outbox #{down.id} dry_run"]


def test_names_are_made_safe_before_they_enter_a_message():
    nasty = "Gate\r\n#2; DROP TABLE x -- ‮\u0000 Somali çay " + "x" * 100
    s = outbox.safe(nasty)
    assert "\n" not in s and "\r" not in s and "\x00" not in s and "‮" not in s and ";" not in s and len(s) <= 24
    body = outbox.render("down", incidents.CAMERA_DOWN, {"id": 1, "subject": nasty, "since": datetime(2026, 11, 3, 9, 0)})
    assert body.count("\n") == 1 and all(ord(c) < 128 for c in body)  # exactly the Somali/English line break, plain characters only
    assert outbox.count_segments("a" * 160) == 1 and outbox.count_segments("a" * 161) == 2 and outbox.count_segments("ç" * 71) == 2


def test_the_outbox_module_has_no_way_to_reach_a_network_or_the_identity_alert_path():
    import inspect
    src = inspect.getsource(outbox)
    for banned in ("urllib", "requests", "smtplib", "http.client", "import socket", "twilio", "TWILIO", "notify", "sms_provider"):
        assert banned not in src.replace("notification_outbox", "").replace("notification-outbox", ""), banned
    assert outbox.provider.name == "dry_run" and outbox.DryRunProvider().send("+252611000000", "x", "k").status == "dry_run"


def test_nothing_touches_the_identity_alert_log_or_the_real_send_path(w, monkeypatch):
    from app import notify
    called = []
    monkeypatch.setattr(notify, "_send_sms", lambda *a, **k: called.append(a) or ("sent", "x"))
    monkeypatch.setattr(notify, "send_email", lambda *a, **k: called.append(a) or ("sent", "x"))
    with dbm.session_factory(system=True) as s:
        before = len(s.scalars(select(NotificationLog)).all())
    w.rig.go(10)
    outage(w.rig, 0)
    play(w, 400)
    assert called == []
    with dbm.session_factory(system=True) as s:
        assert len(s.scalars(select(NotificationLog)).all()) == before


# ================================================================ API and roles
def test_the_outbox_api_is_for_administrators_and_previews_the_wording(w, client):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)
    anon, rev = TestClient(app), TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    for path in ("/api/notification-outbox", "/api/notification-outbox/status", "/api/notification-outbox/preview", "/api/notification-outbox/1"):
        assert anon.get(path).status_code in (401, 403) and rev.get(path).status_code == 403, path
    st = client.get("/api/notification-outbox/status").json()
    assert st["mode"] == "dry_run" and st["provider"] == "dry_run" and st["sends_real_messages"] is False and st["by_status"] == {"dry_run": 1}
    assert st["limits"]["per_recipient_hour"] == 6 and st["rules"]["hold_max_s"] == 150 and st["rules"]["escalate_after_s"] == 900
    pv = client.get("/api/notification-outbox/preview").json()
    assert len(pv) == 6 and all("\n" in p["body"] and "CCTV #12" in p["body"] and p["segments"] >= 1 for p in pv)
    assert [x["status"] for x in client.get("/api/notification-outbox?status=dry_run").json()] == ["dry_run"] and client.get("/api/notification-outbox?status=failed").json() == []
    assert client.get("/api/notification-outbox/99999").status_code == 404


def test_senior_and_it_roles_are_set_per_officer_audited_and_left_alone_when_omitted(client):
    base = {"full_name": "Role Test", "designation": "d", "mobile": "+252633000001"}
    o = client.post("/api/officers", json={**base, "is_senior": True}).json()
    assert o["is_senior"] is True and o["is_it_team"] is False
    r = client.put(f"/api/officers/{o['id']}", json={"full_name": "Role Test", "designation": "d"}).json()  # roles omitted: unchanged
    assert r["is_senior"] is True
    r = client.put(f"/api/officers/{o['id']}", json={"full_name": "Role Test", "designation": "d", "is_senior": False, "is_it_team": True}).json()
    assert (r["is_senior"], r["is_it_team"]) == (False, True)
    acts = " ".join(f"{h['action']} {h['detail']}" for h in client.get(f"/api/officers/{o['id']}/history").json())
    assert "Senior Officer role: True -> False" in acts and "IT Team role: False -> True" in acts and "senior=True" in acts
    assert "+252633000001" not in acts and client.get("/api/officers").json()[0]["is_it_team"] in (True, False)
