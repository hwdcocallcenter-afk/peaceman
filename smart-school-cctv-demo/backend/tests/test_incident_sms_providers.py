"""Incident SMS provider readiness (Phase 2b-1): the adapter seam, the four fail-closed modes, the single-number test guard, delivery-status polling, the watchdog, the circuit
breaker, the paused-by-default runtime switch, SMS consent, offline configuration checking, secret redaction and the global test guard.
NO REAL PROVIDER EXISTS: every provider here is a test-only fake, which cannot be built outside the test runner, and the test guard makes any outside connection fail."""
import io
import json
import logging
import socket
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crypto, incidents, notify, outbox
from app import db as dbm
from app import smsprovider as sp
from app.config import Settings, settings
from app.db import AuditLog, NotificationOutbox, NotificationSwitch, Officer
from app.main import app
from conftest import sign_in_as
from test_health_incidents import STEP, nrig, outage  # noqa: F401
from test_incident_sms_outbox import NUMBERS, audit_texts, make_officer, play, rows, synthetic, who, w  # noqa: F401

SECRET = "SECRETKEY-123456"


@pytest.fixture
def lt(w, monkeypatch):
    """live_test with a test-only fake provider, the approved number belonging to Yard One (Y1), consent recorded for everybody, and the runtime switch resumed."""
    shared = sp.FakeProvider()
    sp.register("fake", lambda env: shared, test_only=True)
    monkeypatch.setattr(outbox, "provider", outbox._DEFAULT_PROVIDER)
    monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "fake")
    monkeypatch.setattr(settings, "incident_sms_test_number", NUMBERS[w.ids["Y1"]])
    with dbm.session_factory(org_id=1) as s:
        for o in s.scalars(select(Officer)):
            o.sms_consent = True
        s.commit()
    resume(1)
    yield SimpleNamespace(w=w, fake=shared, y1=NUMBERS[w.ids["Y1"]])
    sp.unregister("fake")


def resume(org=1):
    with dbm.session_factory(org_id=org) as s:
        outbox.set_switch(s, org, False, "admin", "resumed for the test")


def pause(org=1):
    with dbm.session_factory(org_id=org) as s:
        outbox.set_switch(s, org, True, "admin", "paused for the test")


def yard_fault(w):
    w.rig.go(10)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 45)


# ================================================================ modes fail closed
def test_off_and_dry_run_need_nothing_and_are_what_they_say(monkeypatch):
    monkeypatch.setattr(settings, "sms_incidents_mode", "off")
    assert (sp.evaluate(settings).requested, sp.evaluate(settings).effective) == ("off", "off")
    monkeypatch.setattr(settings, "sms_incidents_mode", "dry_run")
    r = sp.evaluate(settings)
    assert (r.effective, r.problems, r.can_send_real, r.provider) == ("dry_run", [], False, "dry_run")


@pytest.mark.parametrize("mode", ["live_test", "live"])
def test_a_live_mode_without_a_provider_falls_back_to_a_dry_run(monkeypatch, mode):
    monkeypatch.setattr(settings, "sms_incidents_mode", mode)
    r = sp.evaluate(settings)
    assert r.requested == mode and r.effective == "dry_run" and r.can_send_real is False and "INCIDENT_SMS_PROVIDER is not set" in r.problems
    monkeypatch.setattr(settings, "incident_sms_provider", "twilio")
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("not available" in p for p in r.problems)  # the production registry is empty: no provider can be selected


def test_live_test_needs_the_provider_its_credentials_and_exactly_one_valid_test_number(monkeypatch):
    sp.register("fake", lambda env: sp.FakeProvider(env), test_only=True)
    try:
        monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
        monkeypatch.setattr(settings, "incident_sms_provider", "fake")
        r = sp.evaluate(settings)
        assert "INCIDENT_SMS_API_KEY is not set" in r.problems and "INCIDENT_SMS_TEST_NUMBER is not set" in r.problems and r.effective == "dry_run"
        monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
        for bad, word in (("", "not set"), ("+252611000001, +252611000002", "exactly one"), ("0612345", "not a valid"), ("hello", "not a valid")):
            monkeypatch.setattr(settings, "incident_sms_test_number", bad)
            r = sp.evaluate(settings)
            assert r.effective == "dry_run" and r.test_numbers == () and any(word in p for p in r.problems), bad
        for good in ("+252611000004", "+252 61 100 0004", "00252-611-000004", " +252611000004 "):
            monkeypatch.setattr(settings, "incident_sms_test_number", good)
            r = sp.evaluate(settings)
            assert (r.effective, r.problems, r.can_send_real, r.test_numbers) == ("live_test", [], True, ("+252611000004",)), good
            assert r.test_number == "+25*******004"  # only masked is ever shown
    finally:
        sp.unregister("fake")


def test_live_needs_the_second_key_an_organisation_the_engine_and_never_works_under_the_tests(monkeypatch):
    sp.register("real_like", lambda env: sp.FakeProvider(env), test_only=False)  # stands in for a FUTURE real provider; never called
    try:
        monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
        monkeypatch.setattr(settings, "sms_incidents_mode", "live")
        monkeypatch.setattr(settings, "incident_sms_provider", "real_like")
        r = sp.evaluate(settings)
        assert r.effective == "dry_run" and any("cannot be used under the test runner" in p for p in r.problems)  # a real provider refuses to exist while tests run
        monkeypatch.setattr(sp, "testing", lambda: False)  # pretend we are outside the tests, for the configuration logic only
        monkeypatch.setattr(sp, "provider_env", lambda name, prov, environ=None: ({"INCIDENT_SMS_API_KEY": SECRET}, [], None, None))  # the credential store is tested in test_sms_credentials.py; here only the live-mode keys
        r = sp.evaluate(settings)
        assert r.effective == "dry_run" and any("LIVE_CONFIRM" in p for p in r.problems) and any("ORG_ID" in p for p in r.problems)
        monkeypatch.setattr(settings, "incident_sms_live_confirm", "yes")
        monkeypatch.setattr(settings, "incident_sms_org_id", 1)
        monkeypatch.setattr(settings, "incidents_enabled", False)
        r = sp.evaluate(settings)
        assert r.effective == "dry_run" and any("LIVE_CONFIRM" in p for p in r.problems) and any("incident engine is off" in p for p in r.problems)
        monkeypatch.setattr(settings, "incident_sms_live_confirm", sp.CONFIRM_PHRASE)
        monkeypatch.setattr(settings, "incidents_enabled", True)
        r = sp.evaluate(settings)
        assert (r.effective, r.problems, r.can_send_real, r.org_id) == ("live", [], True, 1)
    finally:
        sp.unregister("real_like")


def test_reports_name_missing_variables_but_never_show_a_secret_or_a_full_number(monkeypatch):
    sp.register("fake", lambda env: sp.FakeProvider(env), test_only=True)
    try:
        monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
        monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
        monkeypatch.setattr(settings, "incident_sms_provider", "fake")
        monkeypatch.setattr(settings, "incident_sms_test_number", "+252611000004")
        monkeypatch.setattr(settings, "incident_sms_live_confirm", sp.CONFIRM_PHRASE)
        dump = json.dumps(sp.evaluate(settings).public()) + repr(sp.evaluate(settings))
        assert SECRET not in dump and "252611000004" not in dump and sp.CONFIRM_PHRASE not in dump
        monkeypatch.delenv("INCIDENT_SMS_API_KEY")
        assert "INCIDENT_SMS_API_KEY is not set" in sp.evaluate(settings).problems
    finally:
        sp.unregister("fake")


def test_the_live_modes_fall_back_to_dry_run_end_to_end_and_nothing_real_is_called(w, monkeypatch):
    fake = sp.FakeProvider()
    sp.register("fake", lambda env: fake, test_only=True)
    monkeypatch.setattr(outbox, "provider", outbox._DEFAULT_PROVIDER)
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "fake")  # the credential is missing and there is no test number
    try:
        yard_fault(w)
        assert [r.status for r in rows()] == ["dry_run"] and fake.calls == [] and outbox.mode() == "dry_run" and not w.box.is_real()
    finally:
        sp.unregister("fake")


# ================================================================ the incident settings are separate from the identity-alert SMS
def test_incident_sms_settings_are_separate_from_the_identity_alert_settings(monkeypatch):
    import inspect
    from app import smsprovider
    for module in (outbox, smsprovider):
        src = inspect.getsource(module)
        for banned in ("settings.sms_provider", "settings.twilio", 'getenv("SMS_PROVIDER', "environ[\"SMS_PROVIDER", 'getenv("TWILIO', "from . import notify", "import notify", "notify."):
            assert banned not in src, (module.__name__, banned)
    monkeypatch.setenv("INCIDENT_SMS_PROVIDER", "anything")
    monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
    monkeypatch.setenv("INCIDENT_SMS_MODE", "dry_run")
    s = Settings()
    assert s.sms_provider == "" and s.twilio_auth_token == "" and notify.sms_configured() is False  # incident variables never switch the identity-alert SMS on
    monkeypatch.delenv("INCIDENT_SMS_PROVIDER")
    monkeypatch.setenv("SMS_PROVIDER", "twilio")
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC123456")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "tok-123456")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550001111")
    s = Settings()
    assert s.sms_provider == "twilio" and s.incident_sms_provider == ""  # and the identity-alert variables never name an incident provider
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", s.incident_sms_provider)
    assert sp.evaluate(settings).effective == "dry_run"


# ================================================================ secrets are never shown
def test_settings_never_show_a_secret_in_repr_str_or_a_log_line(monkeypatch, caplog):
    secrets = {"gmail_app_password": "gmail-secret-111", "twilio_auth_token": "twilio-secret-222", "twilio_account_sid": "ACsecret333", "anthropic_api_key": "sk-secret-444",
               "admin_password": "admin-secret-555", "reviewer_password": "rev-secret-666", "gmail_oauth_client_secret": "oauth-secret-777", "incident_sms_live_confirm": "confirm-888",
               "encryption_key": "enc-secret-999"}
    for k, v in secrets.items():
        monkeypatch.setattr(settings, k, v)
    shown = [repr(settings), str(settings), f"{settings}", json.dumps(settings.safe_dict(), default=str)]
    with caplog.at_level(logging.INFO):
        logging.getLogger("t").info("settings are %s and %r", settings, settings)
    shown.append(caplog.text)
    for v in secrets.values():
        assert not any(v in text for text in shown), v
    assert "match_confirm_frames=" in repr(settings) and settings.safe_dict()["incident_sms_live_confirm"] == "***"  # ordinary values stay readable
    monkeypatch.setattr(settings, "gmail_app_password", "")
    assert settings.safe_dict()["gmail_app_password"] == ""  # an empty secret shows as empty, so "not set" is visible


def test_text_headed_for_a_record_or_a_log_is_scrubbed_of_secrets_and_numbers(monkeypatch, caplog):
    monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
    assert sp.scrub(f"failed with key {SECRET} to +252611000004 and 0061 411 222 333", sp.secret_values()) == "failed with key *** to *** and ***"
    assert sp.scrub(None) == "" and sp.scrub("plain text") == "plain text"
    log = outbox.log
    with caplog.at_level(logging.INFO, logger="outbox"):
        log.warning("provider said %s for %s", SECRET, "+252611000004")
    assert SECRET not in caplog.text and "252611000004" not in caplog.text


def test_what_a_provider_says_is_scrubbed_before_it_is_stored(lt):
    lt.fake.script = [sp.SendResult("sent", f"id-{SECRET}", f"accepted for +252611000004 using {SECRET}", f"queued {SECRET}", f"E{SECRET}"[:30], 0, 2)]
    yard_fault(lt.w)
    [r] = rows()
    blob = " ".join([r.reason, r.provider_message_id, r.provider_status, r.provider_error_code])
    assert r.status == "sent" and SECRET not in blob and "252611000004" not in blob and r.billed_segments == 2
    assert not any(SECRET in t or "252611000004" in t for t in audit_texts())


# ================================================================ the global test guard
def test_the_test_runner_leaves_no_incident_sms_setting_active():
    import os
    assert settings.sms_incidents_mode == "off" and settings.incident_sms_provider == "" and settings.incident_sms_test_number == "" and settings.incident_sms_live_confirm == ""
    assert not [k for k in os.environ if k.startswith("INCIDENT_SMS_")] and set(sp._REGISTRY) == {"hormuud"} and outbox.mode() == "off"  # the only registered provider is Hormuud, and under the tests it cannot be built (next test)


def test_a_real_provider_cannot_be_built_while_tests_run_and_a_test_provider_cannot_be_built_otherwise(monkeypatch):
    sp.register("real_like", lambda env: sp.FakeProvider(env), test_only=False)
    sp.register("fake", lambda env: sp.FakeProvider(env), test_only=True)
    try:
        assert sp.available("fake") and not sp.available("real_like")
        with pytest.raises(sp.ProviderError, match="while the tests run"):
            sp.build("real_like", {})
        assert isinstance(sp.build("fake", {}), sp.FakeProvider)
        monkeypatch.setattr(sp, "testing", lambda: False)
        with pytest.raises(sp.ProviderError, match="test adapter"):
            sp.build("fake", {})
        assert sp.build("real_like", {}).name == "fake"
        with pytest.raises(sp.ProviderError, match="not available"):
            sp.build("nonexistent", {})
    finally:
        sp.unregister("real_like")
        sp.unregister("fake")


def test_no_test_can_reach_another_machine():
    with pytest.raises(AssertionError, match="only talk to this machine"):
        socket.create_connection(("93.184.216.34", 80), timeout=1)
    s = socket.socket()
    try:
        with pytest.raises(AssertionError, match="only talk to this machine"):
            s.connect(("8.8.8.8", 53))
    finally:
        s.close()
    import http.client  # plain HTTP: no TLS context is built first (that step can be refused by antivirus software on this machine, which has nothing to do with the guard)
    with pytest.raises(AssertionError, match="only talk to this machine"):
        http.client.HTTPConnection("example.com", 80, timeout=1).connect()
    with pytest.raises(OSError):  # this machine is allowed (nothing listens on port 9, so it is simply refused)
        socket.create_connection(("127.0.0.1", 9), timeout=1)


# ================================================================ the adapter contract (every adapter must pass it)
CONTRACT = [lambda: sp.DryRunProvider(), lambda: sp.FakeProvider(), lambda: sp.NoStatusProvider(), lambda: sp.AllowlistGuard(sp.FakeProvider(), ["+252611000004"])]


@pytest.mark.parametrize("make", CONTRACT)
def test_every_adapter_honours_the_interface(make):
    p = make()
    assert isinstance(p.name, str) and p.name and isinstance(p.capabilities, sp.Capabilities) and isinstance(p.required_env, tuple)
    assert all(n.startswith("INCIDENT_SMS_") for n in p.required_env)  # never the identity-alert variables
    missing = p.validate_config({})
    assert isinstance(missing, list) and all(isinstance(x, str) for x in missing) and len(missing) == len(p.required_env)
    assert all(n in m for n, m in zip(p.required_env, missing)) and p.validate_config({n: "x" for n in p.required_env}) == []
    res = p.send("+252611000004", "hello", "key-1")
    assert isinstance(res, sp.SendResult) and res.status in ("dry_run", "sent", "retry", "rejected")
    st = p.fetch_status("some-id")
    assert isinstance(st, sp.StatusResult) and st.state in ("delivered", "undelivered", "pending", "unknown")
    if not p.capabilities.supports_status_poll:
        assert st.state == "unknown"  # an adapter that cannot report delivery never claims it


def test_the_destination_guard_refuses_everything_but_the_approved_number():
    inner = sp.FakeProvider()
    g = sp.AllowlistGuard(inner, ["+252 61 100 0004"])
    for other in ("+252611000005", "", "0612345", "+15550001111"):
        r = g.send(other, "x", "k")
        assert r.status == "rejected" and r.error_code == "not_allowed"
    assert inner.calls == []
    assert g.send("00252-611-000004", "x", "k").status == "sent" and len(inner.calls) == 1  # the same number, written differently
    empty = sp.AllowlistGuard(inner, [])
    assert empty.send("+252611000004", "x", "k").status == "rejected"  # an empty list allows nobody


# ================================================================ polling
def test_an_accepted_message_becomes_delivered_only_on_the_providers_word(lt):
    lt.fake.poll_script = [sp.StatusResult("pending", "queued"), sp.StatusResult("delivered", "DELIVRD")]
    yard_fault(lt.w)
    [r] = rows()
    assert r.status == "sent" and r.provider_message_id.startswith("fake-") and r.next_status_check_at is not None and r.status_checks == 0
    lt.w.box.process()
    assert lt.fake.polls == []  # not due yet: nothing is asked early
    lt.w.rig.now += 31
    lt.w.box.process()
    [r] = rows()
    assert r.status == "sent" and r.status_checks == 1 and r.provider_status == "queued"
    lt.w.rig.now += 30
    lt.w.box.process()
    assert [x.status for x in rows()] == ["sent"]  # the second wait is 60 s
    lt.w.rig.now += 31
    lt.w.box.process()
    [r] = rows()
    assert r.status == "delivered" and r.delivered_at is not None and r.next_status_check_at is None and r.provider_status == "DELIVRD" and r.status_checks == 2
    assert len(lt.fake.sent_keys) == 1 and len(lt.fake.polls) == 2
    lt.w.rig.now += 5000
    lt.w.box.process()
    assert len(lt.fake.polls) == 2 and len(lt.fake.calls) == 1  # finished: never asked again, never sent again


def test_an_undelivered_report_is_recorded_with_its_code_and_means_nobody_was_told(lt):
    lt.fake.poll_script = [sp.StatusResult("undelivered", "UNDELIV", error_code="30003", detail=f"handset off {SECRET}")]
    yard_fault(lt.w)
    lt.w.rig.now += 31
    lt.w.box.process()
    [r] = rows()
    assert r.status == "undelivered" and r.provider_error_code == "30003" and SECRET not in r.reason and r.next_status_check_at is None
    lt.w.rig.set([lt.w.rig.cam_id], "up")
    play(lt.w, 220)
    assert rows(kind="recovery") == []  # an undelivered message does not count as "told", so there is no recovery message either


def test_an_adapter_that_cannot_report_delivery_leaves_messages_at_sent(lt, monkeypatch):
    plain = sp.NoStatusProvider()
    sp.register("fake", lambda env: plain, test_only=True)
    lt.w.box._prov_key = None  # pick up the newly registered adapter
    yard_fault(lt.w)
    [r] = rows()
    assert r.status == "sent" and r.next_status_check_at is None
    lt.w.rig.now += 100000
    lt.w.box.process()
    assert [x.status for x in rows()] == ["sent"] and plain.polls == []  # never claimed delivered


def test_status_checks_back_off_survive_errors_and_end_in_no_receipt(lt, monkeypatch):
    monkeypatch.setattr(settings, "incident_sms_receipt_timeout_s", 4000)
    lt.fake.poll_script = [RuntimeError("provider down"), sp.StatusResult("unknown"), sp.StatusResult("pending")] + [sp.StatusResult("pending")] * 20
    yard_fault(lt.w)
    waits, last = [], None
    for _ in range(12):
        [r] = rows()
        if r.status != "sent":
            break
        gap = (r.next_status_check_at - incidents._now_dt()).total_seconds()
        waits.append(round(gap))
        lt.w.rig.now += gap + 1
        lt.w.box.process()
    [r] = rows()
    assert waits[0] <= 30 and waits[1:5] == [60, 120, 300, 600] and set(waits[5:]) <= {600}  # growing waits, capped (the first one is what is left of the initial 30 s)
    assert r.status == "no_receipt" and "is unknown" in r.reason and r.delivered_at is None
    assert len(lt.fake.sent_keys) == 1  # errors while asking never lead to a second SMS
    assert lt.w.box.failures == 0 and lt.w.box.breaker_open is False  # and do not trip the breaker


# ================================================================ watchdog
class HangOnce(sp.FakeProvider):
    def __init__(self):
        super().__init__()
        self.hung = False

    def send(self, to, body, key):
        first = not self.hung
        self.hung = True
        if first:
            with self.lock:
                self.calls.append((key, to, body))
            time.sleep(1.0)
            return sp.SendResult("sent", "late-1", "too late")
        return super().send(to, body, key)


def test_a_hung_provider_cannot_block_sending_and_its_message_is_never_resent(lt, monkeypatch):
    hang = HangOnce()
    sp.register("fake", lambda env: hang, test_only=True)
    lt.w.box._prov_key = None
    monkeypatch.setattr(settings, "incident_sms_call_timeout_s", 0.2)
    synthetic(lt.w, 2, officer="Y1", prefix="h")
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    t0 = time.monotonic()
    lt.w.box.process()
    took = time.monotonic() - t0
    st = {r.dedupe_key: r for r in rows()}
    assert took < 0.9 and st["h:0"].status == "unconfirmed" and "no answer within" in st["h:0"].reason and "not re-sent" in st["h:0"].reason
    assert st["h:1"].status == "sent"  # the next message went out in the same pass
    time.sleep(1.0)  # the abandoned call finishes late: its answer changes nothing
    lt.w.rig.now += 5000
    lt.w.box.process()
    assert {r.dedupe_key: r.status for r in rows()} == {"h:0": "unconfirmed", "h:1": "sent"} and len(hang.calls) == 2
    assert lt.w.box.failures == 0 and lt.w.box.breaker_open is False  # the timeout was one failure; the success right after reset the count


def test_a_message_stuck_in_sending_is_recovered_without_a_restart_unless_it_is_in_flight(lt):
    old = incidents._now_dt() - timedelta(hours=1)
    with dbm.session_factory(system=True) as s:
        for key in ("stuck", "active"):
            s.add(NotificationOutbox(organization_id=1, officer_id=lt.w.ids["Y1"], recipient_label="x", role="group", kind="down", dedupe_key=key, body="b", status="sending",
                                     updated_at=old, created_at=old))
        s.commit()
        active_id = s.scalars(select(NotificationOutbox).where(NotificationOutbox.dedupe_key == "active")).one().id
    lt.w.box.inflight.add(active_id)
    lt.w.box.process()
    by = {r.dedupe_key: r.status for r in rows()}
    assert by == {"stuck": "unconfirmed", "active": "sending"}


# ================================================================ circuit breaker
def test_repeated_provider_failures_pause_sending_persistently_until_an_administrator_resumes(lt, client, monkeypatch):
    lt.fake.script = [sp.SendResult("retry", "", "temporarily unavailable")] * 5
    synthetic(lt.w, 7, officer="Y1", prefix="b")
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    lt.w.box.process()
    assert len(lt.fake.calls) == 5 and lt.w.box.breaker_open  # the sixth and seventh were not even tried
    with dbm.session_factory(org_id=1) as s:
        assert outbox.switch_paused(s, 1) is True
    sw = client.get("/api/notification-outbox/switch").json()
    assert sw["paused"] is True and sw["breaker_open"] is True and "automatic pause: 5 provider failures in a row" in sw["reason"] and sw["changed_by"] == "system"
    assert [r.status for r in rows()].count("queued") == 7  # nothing was lost, everything waits
    again = outbox.Outbox()  # a restart: the pause is stored, not remembered
    monkeypatch.setattr(outbox, "box", again)
    n = len(lt.fake.calls)
    lt.w.rig.now += 3000
    again.process()
    assert len(lt.fake.calls) == n
    assert client.post("/api/notification-outbox/switch", json={"paused": False, "reason": "provider fixed"}).status_code == 422  # needs the typed word
    assert client.post("/api/notification-outbox/switch", json={"paused": False, "confirm": "RESUME"}).status_code == 422          # and a reason
    r = client.post("/api/notification-outbox/switch", json={"paused": False, "reason": "provider fixed", "confirm": "RESUME"})
    assert r.status_code == 200 and r.json()["paused"] is False and r.json()["breaker_open"] is False
    lt.w.rig.now += 3000
    again.process()
    assert len(lt.fake.calls) > n


def test_refusals_do_not_count_as_failures_and_a_success_resets_the_count(lt, monkeypatch):
    synthetic(lt.w, 8, officer="Y1", prefix="c")
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    ok = sp.SendResult("sent", "x", "ok")
    lt.fake.script = [sp.SendResult("retry", "", "t")] * 4 + [ok] + [sp.SendResult("retry", "", "t")] * 3
    lt.w.box.process()
    assert lt.w.box.breaker_open is False and lt.w.box.failures == 3  # 4 failures, a success, 3 more: never 5 in a row
    lt.w.box.reset_breaker()
    lt.fake.script = [sp.SendResult("rejected", "", "bad number")] * 6
    synthetic(lt.w, 6, officer="Y1", prefix="d")
    lt.w.box.process()
    assert lt.w.box.breaker_open is False  # a refusal is about one message, not about the provider


def test_the_breaker_only_counts_real_sending(w, monkeypatch):
    fake = sp.FakeProvider(script=[sp.SendResult("retry", "", "t")] * 8)
    monkeypatch.setattr(outbox, "provider", fake)
    synthetic(w, 8, officer="Y1", prefix="e")
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    w.box.process()
    assert w.box.breaker_open is False and w.box.failures == 0  # a dry run never pauses anything


# ================================================================ the runtime switch
def test_sending_starts_paused_and_waits_for_an_administrator(lt, client):
    pause()
    with dbm.session_factory(org_id=1) as s:
        for row in s.scalars(select(NotificationSwitch)):
            s.delete(row)  # no row at all = the state of a fresh installation
        s.commit()
    assert client.get("/api/notification-outbox/switch").json() == {"paused": True, "default_paused": True, "reason": "", "changed_by": None, "changed_at": None, "breaker_open": False}
    yard_fault(lt.w)
    [r] = rows()
    assert r.status == "queued" and "paused" in r.reason and lt.fake.calls == []  # planned, but nothing leaves
    st = client.get("/api/notification-outbox/status").json()
    assert st["paused"] is True and st["sends_real_messages"] is False and st["mode"] == "live_test"
    res = client.post("/api/notification-outbox/switch", json={"paused": False, "reason": "go-live test approved", "confirm": "RESUME"})
    assert res.status_code == 200 and res.json()["changed_by"] == "admin"
    lt.w.rig.now += 40
    lt.w.box.process()
    assert [x.status for x in rows()] == ["sent"] and len(lt.fake.calls) == 1
    assert client.get("/api/notification-outbox/status").json()["sends_real_messages"] is True
    assert client.post("/api/notification-outbox/switch", json={"paused": True}).status_code == 200  # pausing needs no ceremony
    assert client.get("/api/notification-outbox/switch").json()["paused"] is True
    acts = [a for a in audit_texts_all() if "sms sending" in a]
    assert any("sms sending resumed | go-live test approved" in a for a in acts) and any("sms sending paused" in a for a in acts)


def audit_texts_all(org=1):
    with dbm.session_factory(org_id=org) as s:
        return [f"{a.action} | {a.detail}" for a in s.scalars(select(AuditLog))]


def test_the_switch_survives_a_restart_is_per_organisation_and_admin_only(lt, client):
    resume()
    again = outbox.Outbox()
    with dbm.session_factory(system=True) as s:
        assert outbox.switch_paused(s, 1) is False and outbox.switch_paused(s, 2) is True
    anon, rev = TestClient(app), TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    for method, path, body in (("get", "/api/notification-outbox/switch", None), ("post", "/api/notification-outbox/switch", {"paused": True}), ("get", "/api/notification-outbox/config-check", None)):
        for who_ in (anon, rev):
            r = getattr(who_, method)(path, **({"json": body} if body else {}))
            assert r.status_code in (401, 403), (who_, path)
    with dbm.session_factory(system=True) as s:
        s.add(dbm.Organization(id=2, name="Other org"))
        s.commit()
    b = TestClient(app)
    sign_in_as(b, "b-admin", "org_admin", 2)
    assert b.get("/api/notification-outbox/switch").json()["paused"] is True  # the other organisation never inherits a resume
    assert b.post("/api/notification-outbox/switch", json={"paused": False, "reason": "x", "confirm": "RESUME"}).status_code == 200
    with dbm.session_factory(system=True) as s:
        assert outbox.switch_paused(s, 1) is False and outbox.switch_paused(s, 2) is False
    assert again is not None


def test_a_dry_run_does_not_care_about_the_switch(w):
    assert "paused" not in str([r.reason for r in rows()])
    yard_fault(w)
    assert [r.status for r in rows()] == ["dry_run"]  # nothing real to hold back


# ================================================================ single-number live_test
def test_only_the_approved_number_is_ever_planned_or_sent(lt):
    w = lt.w
    w.rig.go(10)
    outage(w.rig, 0)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 220)
    told = [r for r in rows() if r.status == "sent"]
    assert who(w, told) == ["Y1"] and len(lt.fake.calls) == 1  # of everyone planned, exactly the approved number was called
    key, to, body = lt.fake.calls[0]
    assert to == lt.y1 and body.startswith("[TEST] ")
    others = [r for r in rows() if r.officer_id != w.ids["Y1"] and r.status != "suppressed"]
    assert others == []  # every other message stopped at the first check
    sup = [r for r in rows() if "test mode" in r.reason]
    assert sup and all(r.status == "suppressed" and r.reason == "test mode: not the approved test number" for r in sup)
    assert who(w, [r for r in rows() if r.kind == "down" and r.role in ("it", "senior")]) == ["IT1", "S1"]  # they were planned, then spared


def test_check_two_stops_a_wrong_number_that_slipped_past_planning(lt, monkeypatch):
    monkeypatch.setattr(outbox.Outbox, "is_test_officer", lambda self, officer: True)  # check 1 disabled
    w = lt.w
    w.rig.go(10)
    w.rig.set(w.rig.nv_ids[:1], "down")
    play(w, 45)
    assert [(r.status, who(w, [r])[0]) for r in rows()] == [("cancelled", "G1")]
    assert "not the approved test number" in rows()[0].reason and lt.fake.calls == []


def test_check_three_the_provider_wrapper_stops_a_wrong_number_that_slipped_past_both(lt, monkeypatch):
    monkeypatch.setattr(outbox.Outbox, "is_test_officer", lambda self, officer: True)       # check 1 disabled
    monkeypatch.setattr(outbox.Outbox, "_destination_ok", lambda self, number, rep: True)   # check 2 disabled
    w = lt.w
    w.rig.go(10)
    w.rig.set(w.rig.nv_ids[:1], "down")
    play(w, 45)
    [r] = rows()
    assert r.status == "failed" and "approved test list" in r.reason and lt.fake.calls == []  # the real adapter was never called
    assert isinstance(w.box.active_provider(), sp.AllowlistGuard)


def test_the_approved_number_is_matched_however_it_is_written(lt, monkeypatch):
    for written in ("+252 61 100 0004", "00252611000004", "+252-611-000004"):
        monkeypatch.setattr(settings, "incident_sms_test_number", written)
        with dbm.session_factory(org_id=1) as s:
            assert lt.w.box.is_test_officer(s.get(Officer, lt.w.ids["Y1"])) and not lt.w.box.is_test_officer(s.get(Officer, lt.w.ids["G1"]))


def test_test_messages_are_marked_and_limited_per_day(lt, monkeypatch):
    monkeypatch.setattr(settings, "incident_sms_test_max_per_day", 2)
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    synthetic(lt.w, 3, officer="Y1", prefix="t")
    lt.w.box.process()
    st = [r.status for r in rows()]
    assert st == ["sent", "sent", "cancelled"] and "daily limit of test messages" in rows()[2].reason
    assert all(c[2].startswith("[TEST] ") for c in lt.fake.calls) and len(lt.fake.calls) == 2


def test_credentials_bound_to_one_organisation_are_not_used_for_another(lt, monkeypatch):
    monkeypatch.setattr(settings, "incident_sms_org_id", 2)
    yard_fault(lt.w)
    [r] = rows()
    assert r.status == "cancelled" and "another organisation" in r.reason and lt.fake.calls == []


# ================================================================ SMS consent
def test_consent_is_never_assumed_and_is_recorded_by_an_administrator(client):
    o = client.post("/api/officers", json={"full_name": "Consent Test", "designation": "d", "mobile": "+252644000001"}).json()
    assert o["sms_consent"] is False and o["sms_consent_at"] is None and o["sms_consent_by"] is None
    on = client.put(f"/api/officers/{o['id']}", json={"full_name": "Consent Test", "designation": "d", "sms_consent": True}).json()
    assert on["sms_consent"] is True and on["sms_consent_by"] == "admin" and on["sms_consent_at"]
    same = client.put(f"/api/officers/{o['id']}", json={"full_name": "Consent Test", "designation": "d"}).json()  # omitted = unchanged
    assert same["sms_consent"] is True and same["sms_consent_at"] == on["sms_consent_at"]
    off = client.put(f"/api/officers/{o['id']}", json={"full_name": "Consent Test", "designation": "d", "sms_consent": False}).json()
    assert off["sms_consent"] is False and off["sms_consent_at"] is None and off["sms_consent_by"] is None
    acts = " ".join(f"{h['action']} {h['detail']}" for h in client.get(f"/api/officers/{o['id']}/history").json())
    assert "SMS consent recorded" in acts and "SMS consent withdrawn" in acts and "+252644000001" not in acts
    assert client.post("/api/officers", json={"full_name": "C2", "designation": "d", "mobile": "+252644000002", "sms_consent": True}).json()["sms_consent"] is True


def test_real_sending_needs_recorded_consent_but_a_dry_run_does_not(lt, w):
    with dbm.session_factory(org_id=1) as s:
        s.get(Officer, w.ids["Y1"]).sms_consent = False
        s.commit()
    yard_fault(w)
    [r] = rows()
    assert r.status == "cancelled" and r.reason == "no recorded SMS consent for this officer" and lt.fake.calls == []
    assert any("consent" in a for a in audit_texts())


def test_every_existing_officer_starts_without_consent():
    with dbm.session_factory(system=True) as s:
        o = make_officer(s, "Fresh", "+252655000001")
        s.commit()
        assert o.sms_consent is False and o.sms_consent_at is None


# ================================================================ configuration endpoint and command-line check
def test_the_configuration_can_be_checked_offline_from_the_api_and_the_command_line(w, client, monkeypatch):
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
    rep = client.get("/api/notification-outbox/config-check").json()
    assert rep["requested"] == "live_test" and rep["effective"] == "dry_run" and rep["can_send_real"] is False and "INCIDENT_SMS_PROVIDER is not set" in rep["problems"]
    assert SECRET not in json.dumps(rep)
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("check_incident_sms", Path(__file__).parents[1] / "scripts" / "check_incident_sms.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = io.StringIO()
    assert mod.main(out=out) == 0
    text = out.getvalue()
    assert "requested mode : live_test" in text and "effective mode : dry_run" in text and "NOT possible" in text and SECRET not in text
    st = client.get("/api/notification-outbox/status").json()
    assert st["requested_mode"] == "live_test" and st["mode"] == "dry_run" and st["sends_real_messages"] is False and st["paused"] is True and st["consent"]["granted"] == 0


def test_starting_the_sender_says_plainly_when_a_requested_mode_is_not_in_effect(w, monkeypatch, caplog):
    monkeypatch.setattr(settings, "sms_incidents_mode", "live")
    monkeypatch.setenv("INCIDENT_SMS_API_KEY", SECRET)
    sender = outbox.Sender()
    with caplog.at_level(logging.INFO, logger="outbox"):
        sender.start()
    try:
        assert "requested mode live, effective mode dry_run" in caplog.text and "NOT in effect" in caplog.text and "Nothing real can be sent" in caplog.text
        assert SECRET not in caplog.text
    finally:
        sender.stop()


# ================================================================ nothing else changed
def test_the_identity_alert_path_is_untouched(w, monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "_send_sms", lambda *a, **k: calls.append(a) or ("sent", "x"))
    monkeypatch.setattr(notify, "send_email", lambda *a, **k: calls.append(a) or ("sent", "x"))
    assert notify.sms_configured() is False and notify.PHONE_RE.pattern == r"^\+[1-9]\d{6,14}$"
    yard_fault(w)
    assert calls == []
