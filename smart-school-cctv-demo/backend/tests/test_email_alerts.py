"""Gmail alert emails: sent once per genuine identity alert, truthful delivery status, no secrets, no biometrics.

Gmail is replaced by an in-process fake: these tests prove what WOULD be sent and how results are recorded. They do not
prove that a real email reached a real mailbox; that is only established by the administrator's test email.
"""
import logging
import smtplib
import threading
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import db as dbm
from app import notify
from app.config import settings
from app.db import Alert, Camera, Event, NotificationLog, utcnow
from app.main import app
from conftest import img

APP_PASSWORD = "abcdefghijklmnop"

@pytest.fixture(autouse=True)
def _cameras_are_real_sources(client):
    """These tests are about notifications for LIVE alerts, which only real sources send (demo footage never does, see
    test_camera_setup). Make the seeded demo cameras real IP sources so the alert path under test is the real one."""
    from conftest import make_cameras_real
    make_cameras_real()


def camera(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def enroll(c, code, data):
    s = next(s for s in c.get("/api/students").json() if s["student_code"] == code)
    assert c.post(f"/api/students/{s['id']}/enroll", files=img("a.jpg", data)).status_code == 200


def recognize(c, cam_code, data, source="live"):
    """source="live" is what the camera wall and the camera workers send; the Manual Test page sends "lab-test"."""
    return c.post("/api/recognize", data={"camera_id": camera(c, cam_code)["id"], "input_source": source}, files=img("f.jpg", data)).json()


def deliveries(c, alert_id):
    return c.get(f"/api/alerts/{alert_id}/notifications").json()


@pytest.fixture(autouse=True)
def inline(monkeypatch):
    monkeypatch.setattr(notify, "run_inline", True)
    monkeypatch.setattr(notify, "RETRY_DELAYS", ())  # no sleeping in tests


class Mail:
    def __init__(self):
        self.sent, self.fail = [], None

    def __call__(self, msg):
        if self.fail:
            raise self.fail
        self.sent.append(msg)


@pytest.fixture
def mail(monkeypatch):
    monkeypatch.setattr(settings, "gmail_address", "alerts.sender@gmail.com")
    monkeypatch.setattr(settings, "gmail_app_password", APP_PASSWORD)
    monkeypatch.setattr(settings, "alert_recipient_email", "duty.officer@example.com")
    m = Mail()
    monkeypatch.setattr(notify, "smtp_send", m)
    return m


# ---------------------------------------------------------------- configuration is reported truthfully
def test_unconfigured_email_is_reported_as_such_and_never_claims_sent(client, lena):
    st = client.get("/api/notifications/email/status").json()
    assert st["configured"] is False and "GMAIL_ADDRESS" in st["problem"] and st["verified_by_test"] is False
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)
    d = deliveries(client, res["alert_id"])
    assert d["email_configured"] is False and d["deliveries"] == []  # never set up: nothing is recorded, nothing claims "sent"


def test_partly_configured_email_is_recorded_as_unavailable_per_alert(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "gmail_address", "alerts.sender@gmail.com")  # password and recipient still missing
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)
    d = deliveries(client, res["alert_id"])["deliveries"]
    assert [x["status"] for x in d] == ["unavailable"] and "GMAIL_APP_PASSWORD" in d[0]["detail"] and "no email was sent" in d[0]["detail"]

def test_invalid_addresses_are_rejected_as_misconfiguration(client, monkeypatch):
    for name, value in (("gmail_address", "alerts.sender@gmail.com"), ("gmail_app_password", APP_PASSWORD), ("alert_recipient_email", "not-an-address")):
        monkeypatch.setattr(settings, name, value)
    st = client.get("/api/notifications/email/status").json()
    assert st["configured"] is False and "ALERT_RECIPIENT_EMAIL" in st["problem"]


# ---------------------------------------------------------------- what is sent
def test_cross_site_alert_sends_one_email_with_the_alert_facts_and_no_biometrics(client, lena, mail):
    enroll(client, "DEMO-1001", lena)  # registered at Riverside; seen at Hillcrest (CAM-02)
    res = recognize(client, "CAM-02", lena)
    assert res["outcome"] == "cross_branch" and res["event"]["severity"] == "medium" and len(mail.sent) == 1
    msg = mail.sent[0]
    body = msg.get_content()
    assert msg["From"] == "alerts.sender@gmail.com" and msg["To"] == "duty.officer@example.com"
    assert msg["Subject"] == "[Smart CCTV Camera] MEDIUM alert: Cross-site warning - CAM-02 Hillcrest Campus"
    for needle in ("Type: Cross-site warning", "Severity: MEDIUM", "Camera: CAM-02", "Site: Hillcrest Campus", "Time: ", "UTC)",
                   "Person: Ava Thornton (DEMO-1001)", "Registered site: Riverside Campus", "Alert #", "not proof of identity"):
        assert needle in body, needle
    assert "Source: live camera" in body  # a real source; demo footage sends nothing at all (see test_camera_setup)
    assert not msg.is_multipart() and "embedding" not in body.lower() and APP_PASSWORD not in str(msg)  # text only, no secrets
    d = deliveries(client, res["alert_id"])["deliveries"]
    assert [(x["channel"], x["status"]) for x in d] == [("email", "sent")] and d[0]["recipient"] == "d***@example.com"
    assert "duty.officer" not in str(d) and APP_PASSWORD not in str(d)


def test_registered_person_at_home_site_is_low_severity_and_name_can_be_omitted(client, lena, mail, monkeypatch):
    monkeypatch.setattr(settings, "notify_include_name", False)
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-01", lena)
    assert res["outcome"] == "normal" and res["event"]["severity"] == "low"
    body = mail.sent[0].get_content()
    assert "Severity: LOW" in body and "DEMO-1001" in body and "Ava" not in body


def test_severity_rules():
    assert notify.severity("cross_branch", "normal") == "medium" and notify.severity("rule_match", "normal") == "medium"
    assert notify.severity("recognition", "normal") == "low" and notify.severity("cross_branch", "high") == "high"


def test_a_camera_name_cannot_inject_mail_headers(client, lena, mail):
    with dbm.session_factory(system=True) as s:
        s.execute(update(Camera).where(Camera.code == "CAM-02").values(name="Gate\r\nBcc: evil@example.com"))
        s.commit()
    enroll(client, "DEMO-1001", lena)
    recognize(client, "CAM-02", lena)
    msg = mail.sent[0]
    assert "\n" not in msg["Subject"] and msg["Bcc"] is None and "Bcc: evil" not in msg.as_string().split("\n\n")[0]


# ---------------------------------------------------------------- who is never emailed
def test_unknown_faces_and_uncertain_matches_never_send_email(client, lena, messi, relaxed_gates, mail, monkeypatch):
    import cv2
    import numpy as np
    enroll(client, "DEMO-1001", lena)
    big = cv2.imencode(".jpg", cv2.resize(cv2.imdecode(np.frombuffer(messi, np.uint8), 1), None, fx=3, fy=3))[1].tobytes()
    res = recognize(client, "CAM-01", big)
    assert res["outcome"] == "unrecognized" and res["alert_id"] is None
    monkeypatch.setattr(settings, "unknown_face_alerts", True)  # even if unknown-face alerts are switched on
    again = recognize(client, "CAM-02", big)
    assert mail.sent == [] and (again["alert_id"] is None or deliveries(client, again["alert_id"])["deliveries"] == [])


def test_sample_rows_and_other_organizations_are_never_emailed(client, lena, mail, monkeypatch):
    with dbm.session_factory(org_id=settings.default_org_id) as s:
        sample = s.scalars(select(Alert).join(dbm.Event).where(dbm.Event.input_source == "sample", dbm.Event.student_id.is_not(None))).first()
        assert sample is not None
        assert notify.dispatch(sample.id, settings.default_org_id) == [] and mail.sent == []
    enroll(client, "DEMO-1001", lena)
    monkeypatch.setattr(settings, "default_org_id", 99)  # the configured mailbox belongs to organization 99, not this one
    res = recognize(client, "CAM-02", lena)
    assert res["alert_id"] and mail.sent == []


# ---------------------------------------------------------------- duplicate protection
def test_one_alert_is_emailed_at_most_once_even_if_dispatch_runs_again_or_concurrently(client, lena, mail):
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)
    assert len(mail.sent) == 1
    assert notify.dispatch(res["alert_id"], settings.default_org_id) == [{"recipient": "email", "status": "duplicate-skipped"}]
    results = []
    ts = [threading.Thread(target=lambda: results.append(notify.dispatch(res["alert_id"], settings.default_org_id))) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(mail.sent) == 1 and all(r == [{"recipient": "email", "status": "duplicate-skipped"}] for r in results)
    with dbm.session_factory(system=True) as s:
        assert len(s.scalars(select(NotificationLog).where(NotificationLog.alert_id == res["alert_id"], NotificationLog.channel == "email")).all()) == 1


def test_the_same_person_still_in_view_does_not_raise_a_second_alert_or_email(client, lena, mail):
    enroll(client, "DEMO-1001", lena)
    first = recognize(client, "CAM-02", lena)
    second = recognize(client, "CAM-02", lena)
    assert first["alert_id"] and second.get("alert_id") is None and second.get("deduplicated") and len(mail.sent) == 1


# ---------------------------------------------------------------- failures are recorded honestly
def test_wrong_gmail_login_is_failed_not_sent_and_does_not_leak_the_password(client, lena, mail):
    mail.fail = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted " + APP_PASSWORD.encode())
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)
    d = deliveries(client, res["alert_id"])["deliveries"]
    assert d[0]["status"] == "failed" and "app password" in d[0]["detail"] and APP_PASSWORD not in str(d)
    assert res["alert_id"] and res["event"]["severity"] == "medium"  # the alert itself is unaffected


def test_temporary_network_failure_is_retried_then_reported(client, lena, mail, monkeypatch):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0.0,))
    calls = {"n": 0}
    real = mail

    def flaky(msg):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("network down")
        real.sent.append(msg)

    monkeypatch.setattr(notify, "smtp_send", flaky)
    enroll(client, "DEMO-1001", lena)
    ok = deliveries(client, recognize(client, "CAM-02", lena)["alert_id"])["deliveries"][0]
    assert ok["status"] == "sent" and "attempt 2" in ok["detail"] and calls["n"] == 2 and len(real.sent) == 1
    monkeypatch.setattr(notify, "smtp_send", lambda m: (_ for _ in ()).throw(TimeoutError("slow")))
    down = deliveries(client, recognize(client, "CAM-03", lena)["alert_id"])["deliveries"][0]
    assert down["status"] == "failed" and "could not reach Gmail" in down["detail"] and "TimeoutError" in down["detail"]


# ---------------------------------------------------------------- administrator test email
def test_admin_test_email_reports_sent_only_when_gmail_accepts_it(client, mail):
    r = client.post("/api/notifications/email/test")
    assert r.status_code == 200 and r.json()["status"] == "sent" and len(mail.sent) == 1
    assert mail.sent[0]["Subject"] == "[Smart CCTV Camera] Test email" and "No alert has occurred" in mail.sent[0].get_content()
    st = client.get("/api/notifications/email/status").json()
    assert st["configured"] and st["verified_by_test"] and st["last_test"]["status"] == "sent"
    assert st["sender"] == "a***@gmail.com" and st["recipient"] == "d***@example.com"
    assert APP_PASSWORD not in str(st) and "duty.officer" not in str(st) and "alerts.sender" not in str(st)
    assert client.post("/api/notifications/email/test").status_code == 429  # throttled


def test_admin_test_email_failure_is_reported_and_not_verified(client, mail):
    mail.fail = smtplib.SMTPAuthenticationError(535, b"bad")
    r = client.post("/api/notifications/email/test").json()
    assert r["status"] == "failed" and mail.sent == []
    assert client.get("/api/notifications/email/status").json()["verified_by_test"] is False


def test_test_email_when_unconfigured_says_so(client):
    r = client.post("/api/notifications/email/test").json()
    assert r["status"] == "unavailable" and "no email was sent" in r["detail"]


def test_only_an_administrator_can_use_the_email_controls(client, mail):
    anon = TestClient(app)
    assert anon.get("/api/notifications/email/status").status_code == 401 and anon.post("/api/notifications/email/test").status_code == 401
    rv = TestClient(app)
    assert rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert rv.get("/api/notifications/email/status").status_code == 403 and rv.post("/api/notifications/email/test").status_code == 403
    client.event_hooks["request"].clear()  # no CSRF header
    assert client.post("/api/notifications/email/test").status_code == 403 and mail.sent == []


def test_test_email_is_audited_without_secrets(client, mail):
    client.post("/api/notifications/email/test")
    text = client.get("/api/audit").text
    assert "email test: sent" in text and APP_PASSWORD not in text


# ---------------------------------------------------------------- catching up after a gap
def test_catch_up_lists_only_new_pending_alerts_about_registered_people(client, lena):
    first = client.get("/api/alerts/latest").json()
    assert first["items"] == [] and isinstance(first["max_id"], int)  # a fresh page announces nothing old
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)
    got = client.get(f"/api/alerts/latest?after_id={first['max_id']}").json()
    assert [a["id"] for a in got["items"]] == [res["alert_id"]] and got["max_id"] == res["alert_id"]
    assert got["items"][0]["event"]["severity"] == "medium" and got["items"][0]["event"]["camera"]["code"] == "CAM-02"
    assert client.get(f"/api/alerts/latest?after_id={got['max_id']}").json()["items"] == []
    client.post(f"/api/alerts/{res['alert_id']}/review", json={"action": "acknowledge"})
    assert client.get(f"/api/alerts/latest?after_id={first['max_id']}").json()["items"] == []  # no longer pending
    assert TestClient(app).get("/api/alerts/latest").status_code == 401


# ---------------------------------------------------------------- automatic: no administrator click, the real (threaded) path
def wait_for(cond, seconds=8.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def test_a_real_eligible_alert_is_emailed_automatically_in_the_background_without_any_admin_click(client, lena, mail, monkeypatch):
    monkeypatch.setattr(notify, "run_inline", False)  # exactly how the running app delivers: a background thread per alert
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)  # a camera frame creates the alert; nobody opens Notifications or presses a button
    assert res["alert_id"]
    assert wait_for(lambda: len(mail.sent) == 1), "no email was sent automatically"
    time.sleep(0.5)
    assert len(mail.sent) == 1 and notify.last_test == {}  # still exactly one, and the test-email function was never used
    assert wait_for(lambda: [x["status"] for x in deliveries(client, res["alert_id"])["deliveries"]] == ["sent"])
    assert f"Alert #{res['alert_id']}" in mail.sent[0].get_content()


def test_ineligible_alerts_send_nothing_even_in_the_real_threaded_path(client, lena, messi, relaxed_gates, mail, monkeypatch):
    import cv2
    import numpy as np
    monkeypatch.setattr(notify, "run_inline", False)
    enroll(client, "DEMO-1001", lena)
    manual = recognize(client, "CAM-02", lena, source="lab-test")  # an identified person, but a manual test image
    assert manual["alert_id"] and manual["event"]["input_source"] == "lab-test"
    big = cv2.imencode(".jpg", cv2.resize(cv2.imdecode(np.frombuffer(messi, np.uint8), 1), None, fx=3, fy=3))[1].tobytes()
    unknown = recognize(client, "CAM-03", big)  # an unknown face on a live camera
    assert unknown["outcome"] == "unrecognized" and unknown["alert_id"] is None
    with dbm.session_factory(org_id=settings.default_org_id) as s:  # a seeded sample alert
        sample = s.scalars(select(Alert).join(Event).where(Event.input_source == "sample", Event.student_id.is_not(None))).first()
        assert notify.dispatch_email(sample.id, settings.default_org_id) == [] and notify.dispatch(sample.id, settings.default_org_id) == []
    time.sleep(1.0)
    assert mail.sent == []
    assert deliveries(client, manual["alert_id"])["deliveries"] == []  # nothing was even recorded for the manual test


def test_the_thread_the_sweep_and_a_retry_together_still_send_one_email(client, lena, mail, monkeypatch):
    monkeypatch.setattr(notify, "run_inline", False)
    monkeypatch.setattr(notify, "CATCHUP_MIN_AGE", timedelta(0))
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)
    org = settings.default_org_id
    ts = [threading.Thread(target=f) for f in (notify.send_missed, notify.send_missed, lambda: notify.dispatch(res["alert_id"], org),
                                                lambda: notify.dispatch_email(res["alert_id"], org))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert wait_for(lambda: len(mail.sent) >= 1)
    time.sleep(0.8)
    assert len(mail.sent) == 1
    with dbm.session_factory(system=True) as s:
        assert len(s.scalars(select(NotificationLog).where(NotificationLog.alert_id == res["alert_id"], NotificationLog.channel == "email")).all()) == 1


# ---------------------------------------------------------------- catch-up: an automatic safety net, never a flood
def test_catch_up_emails_a_recent_missed_alert_once_but_never_old_or_ineligible_ones(client, lena, monkeypatch):
    enroll(client, "DEMO-1001", lena)
    missed = recognize(client, "CAM-02", lena)  # raised while email was not set up: nothing was sent or recorded
    manual = recognize(client, "CAM-03", lena, source="lab-test")
    assert deliveries(client, missed["alert_id"])["deliveries"] == []
    old = recognize(client, "CAM-01", lena)
    with dbm.session_factory(system=True) as s:  # make one alert 2 hours old
        s.execute(update(Alert).where(Alert.id == old["alert_id"]).values(created_at=utcnow() - timedelta(hours=2)))
        s.commit()
    sent = Mail()
    monkeypatch.setattr(settings, "gmail_address", "alerts.sender@gmail.com")
    monkeypatch.setattr(settings, "gmail_app_password", APP_PASSWORD)
    monkeypatch.setattr(settings, "alert_recipient_email", "duty.officer@example.com")
    monkeypatch.setattr(notify, "smtp_send", sent)
    assert notify.send_missed() == 0 and sent.sent == []  # too fresh: its own delivery thread would still be handling it
    monkeypatch.setattr(notify, "CATCHUP_MIN_AGE", timedelta(0))
    assert notify.send_missed() == 1 and len(sent.sent) == 1 and f"Alert #{missed['alert_id']}" in sent.sent[0].get_content()
    assert notify.send_missed() == 0 and len(sent.sent) == 1  # already handled: never repeated
    assert deliveries(client, old["alert_id"])["deliveries"] == [] and deliveries(client, manual["alert_id"])["deliveries"] == []


def test_background_catch_up_starts_and_stops_cleanly(client, mail):
    notify.start_background()
    start = time.time()
    notify.stop_background()
    assert time.time() - start < 3.5


# ---------------------------------------------------------------- startup: configuration is checked and reported clearly
def test_startup_reports_missing_configuration_clearly(client, caplog):
    with caplog.at_level(logging.INFO, logger="notify"):
        notify.startup_check()
    assert any("Email alerts are OFF" in r.getMessage() and "GMAIL_ADDRESS" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)
    st = client.get("/api/notifications/email/status").json()
    assert st["configured"] is False and st["startup_check"]["status"] == "unavailable"


def test_startup_signs_in_to_gmail_without_sending_anything(client, mail, monkeypatch, caplog):
    probes = []
    monkeypatch.setattr(notify, "smtp_probe", lambda: probes.append(1))
    with caplog.at_level(logging.INFO, logger="notify"):
        notify.startup_check()
    st = client.get("/api/notifications/email/status").json()
    assert probes == [1] and mail.sent == [] and st["startup_check"]["status"] == "ok" and st["verified_by_test"] is False
    assert any("alerts will be emailed automatically" in r.getMessage() for r in caplog.records)
    assert APP_PASSWORD not in caplog.text and "duty.officer" not in caplog.text and "alerts.sender" not in caplog.text


def test_startup_reports_a_rejected_gmail_login_without_leaking_the_password(client, mail, monkeypatch, caplog):
    def reject():
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials " + APP_PASSWORD.encode())
    monkeypatch.setattr(notify, "smtp_probe", reject)
    with caplog.at_level(logging.INFO, logger="notify"):
        notify.startup_check()
    st = client.get("/api/notifications/email/status").json()
    assert st["startup_check"]["status"] == "failed" and "app password" in st["startup_check"]["detail"]
    assert any(r.levelno == logging.WARNING and "REJECTED" in r.getMessage() for r in caplog.records)
    assert APP_PASSWORD not in caplog.text and APP_PASSWORD not in str(st)


def test_an_untrusted_gmail_certificate_is_explained_not_retried_and_never_bypassed(client, lena, mail, monkeypatch, caplog):
    import ssl
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0.0, 0.0))
    calls = {"n": 0}

    def intercepted(msg):
        calls["n"] += 1
        raise ssl.SSLCertVerificationError(1, "unable to get local issuer certificate")

    monkeypatch.setattr(notify, "smtp_send", intercepted)
    r = client.post("/api/notifications/email/test").json()
    assert r["status"] == "failed" and "Avast" in r["detail"] and "never switched off" in r["detail"] and calls["n"] == 1  # no retries
    enroll(client, "DEMO-1001", lena)
    d = deliveries(client, recognize(client, "CAM-02", lena)["alert_id"])["deliveries"][0]
    assert d["status"] == "failed" and "does not trust" in d["detail"]
    monkeypatch.setattr(notify, "smtp_probe", lambda: (_ for _ in ()).throw(ssl.SSLCertVerificationError(1, "x")))
    with caplog.at_level(logging.INFO, logger="notify"):
        notify.startup_check()
    assert notify.last_check["status"] == "failed" and any("NOT trusted" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- the real connection routine, with a fake smtplib
# A scripted fake of smtplib: each port can be told to fail at a given step (connect / tls / login / send) with a given error.
# The REAL notify code runs on top of it, so these tests check the real fallback, staging and retry logic. Nothing leaves the PC.
import ssl as _ssl  # noqa: E402


class FakeGmail:
    def __init__(self):
        self.plan = {465: {}, 587: {}}  # port -> {step: exception}
        self.log = []                   # (port, step) actually performed
        self.delivered = []             # subjects Gmail "accepted"
        self.contexts = []              # the TLS contexts the app passed in

    def fail(self, port, step, exc):
        self.plan[port][step] = exc

    def hit(self, port, step):
        self.log.append((port, step))
        e = self.plan[port].get(step)
        if e is not None:
            raise e


def _make_classes(g):
    class Conn:
        def __init__(self, port):
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def ehlo(self):
            return (250, b"ok")

        def close(self):
            pass

        def login(self, user, pw):
            assert pw == APP_PASSWORD
            g.hit(self.port, "login")

        def send_message(self, msg):
            g.hit(self.port, "send")
            g.delivered.append(msg["Subject"])
            return {}

    class SSL(Conn):
        def __init__(self, host, port, timeout=None, context=None):
            super().__init__(port)
            g.contexts.append(context)
            g.hit(port, "connect")
            g.hit(port, "tls")

    class Plain(Conn):
        def __init__(self, host, port, timeout=None):
            super().__init__(port)
            g.hit(port, "connect")

        def starttls(self, context=None):
            g.contexts.append(context)
            g.hit(self.port, "tls")
            return (220, b"go ahead")

    return SSL, Plain


@pytest.fixture
def gmail(monkeypatch):
    g = FakeGmail()
    ssl_cls, plain_cls = _make_classes(g)
    monkeypatch.setattr(smtplib, "SMTP_SSL", ssl_cls)
    monkeypatch.setattr(smtplib, "SMTP", plain_cls)
    monkeypatch.setattr(notify, "via", "")
    monkeypatch.setattr(notify, "_preferred", "")
    monkeypatch.setattr(settings, "gmail_address", "alerts.sender@gmail.com")
    monkeypatch.setattr(settings, "gmail_app_password", APP_PASSWORD)
    monkeypatch.setattr(settings, "alert_recipient_email", "duty.officer@example.com")
    monkeypatch.setattr(notify, "smtp_send", notify._gmail_send)  # the REAL sending routine
    return g


def untrusted():
    return _ssl.SSLCertVerificationError(1, "unable to get local issuer certificate")


def disconnected():
    return smtplib.SMTPServerDisconnected("Connection unexpectedly closed")


def a_test_message():
    from email.message import EmailMessage
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "s", "alerts.sender@gmail.com", "duty.officer@example.com"
    m.set_content("x")
    return m


def test_port_465_is_used_when_it_works_and_587_is_never_tried(gmail):
    assert notify.send_email(a_test_message(), retries=False)[0] == "sent"
    assert {p for p, _ in gmail.log} == {465} and notify.via == "port 465 (SSL)"


def test_untrusted_465_falls_back_to_587_starttls_with_full_verification(gmail):
    gmail.fail(465, "tls", untrusted())  # what Avast's "Untrusted Root" causes on 465
    status, detail = notify.send_email(a_test_message(), retries=False)
    assert status == "sent" and "port 587 (STARTTLS)" in detail and gmail.delivered == ["s"]
    assert all(c.verify_mode == _ssl.CERT_REQUIRED and c.check_hostname for c in gmail.contexts)  # never relaxed on any path


def test_a_disconnect_on_465_falls_back_to_587_regression(gmail):
    gmail.fail(465, "tls", disconnected())  # SMTPServerDisconnected while connecting: previously retried on 465 only
    status, detail = notify.send_email(a_test_message(), retries=False)
    assert status == "sent" and "port 587" in detail


def test_a_disconnect_during_sign_in_on_465_falls_back_to_587(gmail):
    gmail.fail(465, "login", disconnected())
    assert notify.send_email(a_test_message(), retries=False)[0] == "sent"
    assert (587, "login") in gmail.log and gmail.delivered == ["s"]


def test_the_working_method_is_remembered_so_the_broken_port_is_not_tried_first_every_time(gmail):
    gmail.fail(465, "tls", untrusted())
    notify.send_email(a_test_message(), retries=False)
    gmail.log.clear()
    notify.send_email(a_test_message(), retries=False)
    assert gmail.log[0][0] == 587 and 465 not in {p for p, _ in gmail.log}


def test_a_disconnect_while_the_message_is_being_sent_is_not_resent_on_the_other_port(gmail):
    gmail.fail(465, "send", disconnected())  # Gmail may already have the message: switching ports could send it twice
    status, detail = notify.send_email(a_test_message(), retries=False)
    assert status == "failed" and (587, "send") not in gmail.log
    assert "SMTPServerDisconnected during sending on port 465 (SSL)" in detail  # the exact step is reported


def test_both_ports_disconnecting_reports_the_step_and_is_retried_a_bounded_number_of_times(gmail, monkeypatch):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0.0, 0.0))
    gmail.fail(465, "tls", disconnected())
    gmail.fail(587, "tls", disconnected())
    status, detail = notify.send_email(a_test_message())
    assert status == "failed" and "after 3 attempt(s)" in detail and "SMTPServerDisconnected during TLS connection on port 465" in detail
    assert sum(1 for _, step in gmail.log if step == "connect") == 6  # 3 attempts x 2 methods, then it stops
    assert gmail.delivered == []


def test_wrong_password_is_not_retried_and_not_tried_on_the_other_port(gmail):
    gmail.fail(465, "login", smtplib.SMTPAuthenticationError(535, b"bad credentials"))
    status, detail = notify.send_email(a_test_message())
    assert status == "failed" and "rejected the sign-in" in detail and APP_PASSWORD not in detail
    assert [s for _, s in gmail.log].count("login") == 1 and 587 not in {p for p, _ in gmail.log}


def test_both_ports_untrusted_trusts_nothing_and_sends_no_password(gmail):
    gmail.fail(465, "tls", untrusted())
    gmail.fail(587, "tls", untrusted())
    status, detail = notify.send_email(a_test_message())
    assert status == "failed" and detail == notify.UNTRUSTED_CERT
    assert not any(step == "login" for _, step in gmail.log)


def test_a_partly_refused_message_is_never_recorded_as_sent(gmail, monkeypatch):
    monkeypatch.setattr(smtplib.SMTP_SSL, "send_message", lambda self, m: {"duty.officer@example.com": (550, b"no")})
    assert notify.send_email(a_test_message(), retries=False)[0] == "failed"


def test_an_eligible_live_alert_is_emailed_automatically_through_the_real_routine_after_an_avast_disconnect(client, lena, gmail):
    gmail.fail(465, "tls", disconnected())
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-02", lena)  # a live frame; nobody presses any button
    d = deliveries(client, res["alert_id"])["deliveries"]
    assert len(d) == 1 and d[0]["status"] == "sent" and "587" in d[0]["detail"]
    assert gmail.delivered == [f"[Smart CCTV Camera] {gmail.delivered[0].split('] ', 1)[1]}"]  # exactly one email


def test_an_alert_gmail_could_not_be_reached_for_is_retried_later_boundedly_and_only_once_successfully(client, lena, gmail, monkeypatch):
    gmail.fail(465, "tls", disconnected())
    gmail.fail(587, "tls", disconnected())
    enroll(client, "DEMO-1001", lena)
    aid = recognize(client, "CAM-02", lena)["alert_id"]
    assert deliveries(client, aid)["deliveries"][0]["status"] == "failed"
    age = lambda: dbm.session_factory(system=True)  # noqa: E731

    def make_old():
        with age() as s:
            s.execute(update(NotificationLog).where(NotificationLog.alert_id == aid).values(ts=utcnow() - timedelta(minutes=3)))
            s.commit()

    make_old()
    for _ in range(10):  # many sweeps while Gmail is still unreachable: bounded to MAX_ROUNDS in total
        notify.retry_temporary_failures()
        make_old()
    row = deliveries(client, aid)["deliveries"][0]
    assert row["status"] == "failed" and row["detail"].endswith(f"[round {notify.MAX_ROUNDS}]")
    connects = sum(1 for _, st in gmail.log if st == "connect")
    assert connects == 2 * notify.MAX_ROUNDS  # first round + 3 later rounds, each trying both ports once


def test_a_later_round_succeeds_once_and_is_never_repeated(client, lena, gmail):
    gmail.fail(465, "tls", disconnected())
    gmail.fail(587, "tls", disconnected())
    enroll(client, "DEMO-1001", lena)
    aid = recognize(client, "CAM-02", lena)["alert_id"]
    with dbm.session_factory(system=True) as s:
        s.execute(update(NotificationLog).where(NotificationLog.alert_id == aid).values(ts=utcnow() - timedelta(minutes=3)))
        s.commit()
    gmail.plan[587].clear()  # the network recovers
    assert notify.retry_temporary_failures() == 1
    assert notify.retry_temporary_failures() == 0  # sent once; never again
    assert len(gmail.delivered) == 1 and deliveries(client, aid)["deliveries"][0]["status"] == "sent"


def test_permanent_failures_are_never_retried_by_the_later_rounds(client, lena, gmail):
    gmail.fail(465, "login", smtplib.SMTPAuthenticationError(535, b"bad"))
    enroll(client, "DEMO-1001", lena)
    aid = recognize(client, "CAM-02", lena)["alert_id"]
    with dbm.session_factory(system=True) as s:
        s.execute(update(NotificationLog).where(NotificationLog.alert_id == aid).values(ts=utcnow() - timedelta(minutes=3)))
        s.commit()
    gmail.log.clear()
    assert notify.retry_temporary_failures() == 0 and gmail.log == []


def test_manual_tests_and_unknown_faces_are_not_emailed_by_the_retry_rounds_either(client, lena, gmail):
    gmail.fail(465, "tls", disconnected())
    gmail.fail(587, "tls", disconnected())
    enroll(client, "DEMO-1001", lena)
    manual = recognize(client, "CAM-02", lena, source="lab-test")
    assert not deliveries(client, manual["alert_id"])["deliveries"] if manual.get("alert_id") else True
    gmail.plan[465].clear(), gmail.plan[587].clear()
    notify.retry_temporary_failures()
    assert gmail.delivered == []


def avast_abort():
    """What this laptop really produced: STARTTLS verified on 587, then the connection is aborted locally at AUTH."""
    try:
        raise ConnectionAbortedError(10053, "An established connection was aborted by the software in your host machine")
    except ConnectionAbortedError as inner:
        try:
            raise smtplib.SMTPServerDisconnected(f"Connection unexpectedly closed: {inner}")
        except smtplib.SMTPServerDisconnected as outer:
            return outer


def test_regression_a_local_abort_at_sign_in_on_587_is_reported_as_such_not_as_an_untrusted_certificate(gmail):
    gmail.fail(465, "tls", untrusted())
    gmail.fail(587, "login", avast_abort())
    status, detail = notify.send_email(a_test_message(), retries=False)
    assert status == "failed" and detail != notify.UNTRUSTED_CERT
    assert "SMTPServerDisconnected during sign-in on port 587 (STARTTLS)" in detail
    assert "Windows error 10053" in detail and "not by Gmail" in detail and APP_PASSWORD not in detail
    assert gmail.delivered == []


def test_the_startup_check_reports_the_local_abort_too(client, gmail, monkeypatch):
    monkeypatch.setattr(notify, "smtp_probe", notify._gmail_probe)
    gmail.fail(465, "tls", untrusted())
    gmail.fail(587, "login", avast_abort())
    notify.startup_check()
    st = client.get("/api/notifications/email/status").json()["startup_check"]
    assert st["status"] == "failed" and "Windows error 10053" in st["detail"] and "sign-in on port 587" in st["detail"]
