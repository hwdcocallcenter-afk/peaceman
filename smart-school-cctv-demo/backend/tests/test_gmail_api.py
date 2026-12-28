"""Gmail API (HTTPS) transport: the real app code runs against a scripted fake of Google's token and send endpoints.

These tests prove what WOULD be sent and how answers are handled. They do not prove that a real message reached a mailbox.
"""
import base64
import json
import urllib.parse
from email import message_from_bytes

import pytest
from sqlalchemy import update

from app import db as dbm
from app import gmail_api, notify
from app.config import settings
from app.db import NotificationLog, utcnow
from conftest import img

SECRET = "client-secret-xyz"
REFRESH = "refresh-token-abc"

@pytest.fixture(autouse=True)
def _cameras_are_real_sources(client):
    """These tests are about notifications for LIVE alerts, which only real sources send (demo footage never does, see
    test_camera_setup). Make the seeded demo cameras real IP sources so the alert path under test is the real one."""
    from conftest import make_cameras_real
    make_cameras_real()


class FakeGoogle:
    def __init__(self):
        self.token_answers = []   # queued (status, json) for the token endpoint; default = a fresh access token
        self.send_answers = []    # queued (status, json) for the send endpoint; default = accepted
        self.calls = []           # (endpoint, parsed body, headers)
        self.sent = []            # decoded messages Google "accepted"

    def __call__(self, url, body, headers):
        if url == gmail_api.TOKEN_URL:
            self.calls.append(("token", dict(urllib.parse.parse_qsl(body.decode())), headers))
            return self.token_answers.pop(0) if self.token_answers else (200, {"access_token": f"at-{len(self.calls)}", "expires_in": 3600})
        if url == gmail_api.SEND_URL:
            self.calls.append(("send", json.loads(body), headers))
            ans = self.send_answers.pop(0) if self.send_answers else (200, {"id": f"msg-{len(self.sent) + 1}"})
            if ans[0] == 200 and ans[1].get("id"):
                self.sent.append(message_from_bytes(base64.urlsafe_b64decode(json.loads(body)["raw"])))
            return ans
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def google(client, monkeypatch):
    g = FakeGoogle()
    monkeypatch.setattr(gmail_api, "http_post", g)
    monkeypatch.setattr(settings, "gmail_address", "alerts.sender@gmail.com")
    monkeypatch.setattr(settings, "alert_recipient_email", "duty.officer@example.com")
    monkeypatch.setattr(settings, "gmail_app_password", "")  # not needed for the API
    monkeypatch.setattr(settings, "gmail_oauth_client_id", "client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "gmail_oauth_client_secret", SECRET)
    monkeypatch.setattr(notify, "smtp_send", notify._send_by_transport)  # the REAL routing
    monkeypatch.setattr(notify, "RETRY_DELAYS", ())
    monkeypatch.setattr(notify, "run_inline", True)

    def no_smtp(*a, **k):
        raise AssertionError("SMTP must not be used once the Gmail API is authorised")
    monkeypatch.setattr(notify, "_gmail_send", no_smtp)
    gmail_api.save_authorisation(REFRESH, "alerts.sender@gmail.com")
    return g


def enroll_and_recognize(c, lena, source="live", cam="CAM-02"):
    s = next(s for s in c.get("/api/students").json() if s["student_code"] == "DEMO-1001")
    assert c.post(f"/api/students/{s['id']}/enroll", files=img("a.jpg", lena)).status_code == 200
    cid = next(x for x in c.get("/api/cameras").json() if x["code"] == cam)["id"]
    return c.post("/api/recognize", data={"camera_id": cid, "input_source": source}, files=img("f.jpg", lena)).json()


def deliveries(c, alert_id):
    return c.get(f"/api/alerts/{alert_id}/notifications").json()["deliveries"]


# ---------------------------------------------------------------- choosing the transport
def test_auto_uses_smtp_until_authorised_then_the_gmail_api(client, monkeypatch):
    monkeypatch.setattr(settings, "gmail_oauth_client_id", "id")
    monkeypatch.setattr(settings, "gmail_oauth_client_secret", "s")
    assert notify.email_transport() == "smtp"
    gmail_api.save_authorisation("rt", "a@gmail.com")
    assert notify.email_transport() == "gmail_api"
    monkeypatch.setattr(settings, "email_transport", "smtp")  # an explicit choice always wins
    assert notify.email_transport() == "smtp"


def test_gmail_api_configuration_problems_are_named_without_secrets(client, monkeypatch):
    monkeypatch.setattr(settings, "email_transport", "gmail_api")
    monkeypatch.setattr(settings, "gmail_address", "alerts.sender@gmail.com")
    monkeypatch.setattr(settings, "alert_recipient_email", "duty.officer@example.com")
    assert "GMAIL_OAUTH_CLIENT_ID" in notify.email_problem()
    monkeypatch.setattr(settings, "gmail_oauth_client_id", "id")
    monkeypatch.setattr(settings, "gmail_oauth_client_secret", SECRET)
    assert "gmail_authorize.py" in notify.email_problem()  # client set, but nobody has approved sending yet
    gmail_api.save_authorisation(REFRESH)
    assert notify.email_problem() is None  # no app password is needed on this route


def test_the_refresh_token_is_stored_encrypted_never_in_plain_text(google):
    raw = settings.gmail_token_file.read_text(encoding="utf-8")
    assert REFRESH not in raw and "alerts.sender" not in raw
    assert gmail_api.authorised_account() == "alerts.sender@gmail.com"


# ---------------------------------------------------------------- sending
def test_an_eligible_live_alert_is_emailed_automatically_over_https_once(client, lena, google):
    res = enroll_and_recognize(client, lena)  # a live frame; nobody presses anything
    d = deliveries(client, res["alert_id"])
    assert len(d) == 1 and d[0]["status"] == "sent" and "Gmail API (HTTPS)" in d[0]["detail"]
    assert len(google.sent) == 1
    m = google.sent[0]
    assert m["To"] == "duty.officer@example.com" and m["From"] == "alerts.sender@gmail.com" and m["Subject"].startswith("[Smart CCTV Camera]")
    token_call = next(c for c in google.calls if c[0] == "token")
    assert token_call[1]["grant_type"] == "refresh_token" and token_call[1]["refresh_token"] == REFRESH
    send_call = next(c for c in google.calls if c[0] == "send")
    assert send_call[2]["Authorization"].startswith("Bearer at-")
    notify.dispatch_email(res["alert_id"], settings.default_org_id)  # dispatch again: still one email
    assert len(google.sent) == 1


def test_unknown_faces_manual_tests_and_samples_are_never_emailed_on_this_route(client, lena, google):
    manual = enroll_and_recognize(client, lena, source="lab-test")
    assert google.sent == [] and (not manual.get("alert_id") or deliveries(client, manual["alert_id"]) == [])


def test_the_access_token_is_reused_and_refreshed_once_when_google_says_it_expired(google):
    from email.message import EmailMessage
    msg = EmailMessage(); msg["Subject"], msg["From"], msg["To"] = "s", "alerts.sender@gmail.com", "duty.officer@example.com"; msg.set_content("x")
    assert notify.send_email(msg)[0] == "sent"
    assert notify.send_email(msg)[0] == "sent"
    assert [c[0] for c in google.calls].count("token") == 1  # cached between sends
    google.send_answers = [(401, {"error": {"code": 401}})]  # expired early
    assert notify.send_email(msg)[0] == "sent"
    assert [c[0] for c in google.calls].count("token") == 2 and len(google.sent) == 3


def test_a_revoked_authorisation_fails_clearly_is_not_retried_and_leaks_nothing(client, lena, google):
    gmail_api.forget_access_token()
    google.token_answers = [(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})]
    res = enroll_and_recognize(client, lena)
    d = deliveries(client, res["alert_id"])[0]
    assert d["status"] == "failed" and "gmail_authorize.py" in d["detail"] and "invalid_grant" in d["detail"]
    assert REFRESH not in d["detail"] and SECRET not in d["detail"] and "expired or revoked" not in d["detail"]
    assert [c[0] for c in google.calls].count("token") == 1 and google.sent == []
    with dbm.session_factory(system=True) as s:  # permanent: the later rounds must not hammer Google either
        s.execute(update(NotificationLog).values(ts=utcnow() - __import__("datetime").timedelta(minutes=3)))
        s.commit()
    assert notify.retry_temporary_failures() == 0 and [c[0] for c in google.calls].count("token") == 1


def test_google_being_unreachable_is_retried_boundedly_then_recovers_in_a_later_round(client, lena, google, monkeypatch):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0.0, 0.0))
    real = google.__call__

    def down(url, body, headers):
        raise gmail_api.ApiTemporary("URLError")
    monkeypatch.setattr(gmail_api, "http_post", down)
    res = enroll_and_recognize(client, lena)
    d = deliveries(client, res["alert_id"])[0]
    assert d["status"] == "failed" and "could not reach Gmail after 3 attempt(s)" in d["detail"] and "Gmail API" in d["detail"]
    with dbm.session_factory(system=True) as s:
        s.execute(update(NotificationLog).values(ts=utcnow() - __import__("datetime").timedelta(minutes=3)))
        s.commit()
    monkeypatch.setattr(gmail_api, "http_post", real)  # Google is reachable again
    assert notify.retry_temporary_failures() == 1 and len(google.sent) == 1
    assert notify.retry_temporary_failures() == 0 and len(google.sent) == 1


def test_a_message_google_refuses_is_failed_not_sent(google):
    from email.message import EmailMessage
    msg = EmailMessage(); msg["Subject"], msg["From"], msg["To"] = "s", "alerts.sender@gmail.com", "duty.officer@example.com"; msg.set_content("x")
    google.send_answers = [(400, {"error": {"code": 400, "message": "Invalid To header"}})]
    status, detail = notify.send_email(msg)
    assert status == "failed" and "HTTP 400" in detail and google.sent == []


def test_a_200_without_a_message_id_is_never_recorded_as_sent(google):
    from email.message import EmailMessage
    msg = EmailMessage(); msg["Subject"], msg["From"], msg["To"] = "s", "a@gmail.com", "b@example.com"; msg.set_content("x")
    google.send_answers = [(200, {})] * 3
    assert notify.send_email(msg)[0] == "failed"


def test_startup_check_signs_in_over_https_without_sending(client, google, monkeypatch):
    monkeypatch.setattr(notify, "smtp_probe", notify._gmail_probe)
    notify.startup_check()
    st = client.get("/api/notifications/email/status").json()
    assert st["transport"] == "gmail_api" and st["startup_check"]["status"] == "ok" and "Gmail API" in st["startup_check"]["detail"]
    assert st["authorised_account"] == "a***@gmail.com" and google.sent == []
    assert SECRET not in json.dumps(st) and REFRESH not in json.dumps(st)


def test_admin_test_email_goes_over_https_and_reports_sent_only_when_accepted(client, google):
    r = client.post("/api/notifications/email/test").json()
    assert r["status"] == "sent" and "Gmail API (HTTPS)" in r["detail"] and len(google.sent) == 1


# ---------------------------------------------------------------- the one-time authorisation
def test_authorise_url_asks_only_to_send_and_uses_pkce(client, monkeypatch):
    monkeypatch.setattr(settings, "gmail_oauth_client_id", "cid")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(gmail_api.authorise_url("http://127.0.0.1:5000", "st", "ch")).query))
    assert q["scope"].split() == ["openid", "email", "https://www.googleapis.com/auth/gmail.send"]  # no read access
    assert q["code_challenge_method"] == "S256" and q["access_type"] == "offline" and q["redirect_uri"].startswith("http://127.0.0.1")
    assert "client_secret" not in q


def test_exchange_code_requires_the_send_permission_and_reads_the_account(client, monkeypatch):
    monkeypatch.setattr(settings, "gmail_oauth_client_id", "cid")
    monkeypatch.setattr(settings, "gmail_oauth_client_secret", SECRET)
    claims = base64.urlsafe_b64encode(json.dumps({"email": "alerts.sender@gmail.com"}).encode()).decode().rstrip("=")
    answers = [(200, {"refresh_token": "r1", "scope": "openid email", "id_token": f"h.{claims}.s"}),
               (200, {"refresh_token": "r2", "scope": "openid https://www.googleapis.com/auth/gmail.send email", "id_token": f"h.{claims}.s"})]
    monkeypatch.setattr(gmail_api, "http_post", lambda url, body, headers: answers.pop(0))
    with pytest.raises(gmail_api.ApiAuthError, match="gmail.send"):
        gmail_api.exchange_code("c", "http://127.0.0.1:1", "v")  # the person un-ticked the send permission
    assert gmail_api.exchange_code("c", "http://127.0.0.1:1", "v") == ("r2", "alerts.sender@gmail.com")
