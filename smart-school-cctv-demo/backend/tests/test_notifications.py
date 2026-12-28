"""Identity-match notifications: only reliable matches notify, delivery is reported truthfully, no biometrics leave.

The SMS provider is replaced by an in-process fake transport: these tests prove what WOULD be sent and how results are
recorded. They do not prove that a real SMS was delivered.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import notify
from app.config import settings
from app.main import app
from conftest import img


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def camera(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def recognize(c, code, data):
    return c.post("/api/recognize", data={"camera_id": camera(c, code)["id"]}, files=img("f.jpg", data)).json()


def enroll(c, code, data):
    r = c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img("a.jpg", data))
    assert r.status_code == 200, r.text


def add_recipient(c, **kw):
    body = {"name": "Duty officer", "phone": "+15551234567", **kw}
    r = c.post("/api/notifications/recipients", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def deliveries(c, alert_id):
    return c.get(f"/api/alerts/{alert_id}/notifications").json()


@pytest.fixture(autouse=True)
def inline(monkeypatch):
    monkeypatch.setattr(notify, "run_inline", True)


@pytest.fixture
def sms(monkeypatch):
    """Configure SMS with a fake transport that records requests instead of contacting a provider."""
    calls = {"requests": [], "code": 201}
    monkeypatch.setattr(settings, "sms_provider", "twilio")
    monkeypatch.setattr(settings, "twilio_account_sid", "ACtest")
    monkeypatch.setattr(settings, "twilio_auth_token", "secret-token")
    monkeypatch.setattr(settings, "twilio_from", "+15550000000")

    def fake(url, form, user, password):
        calls["requests"].append({"url": url, "form": form, "user": user})
        if isinstance(calls["code"], Exception):
            raise calls["code"]
        return calls["code"]

    monkeypatch.setattr(notify, "transport", fake)
    return calls


# ---- configuration is reported truthfully
def test_unconfigured_sms_is_reported_unavailable_and_nothing_claims_sent(client, lena):
    st = client.get("/api/notifications/status").json()
    assert st["sms_configured"] is False and "unavailable" in st["message"].lower()
    assert client.get("/api/config").json()["sms_configured"] is False
    add_recipient(client)
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-01", lena)
    assert res["outcome"] == "normal" and res["alert_id"]
    d = deliveries(client, res["alert_id"])
    assert d["sms_configured"] is False
    assert [x["status"] for x in d["deliveries"]] == ["unavailable"]
    assert "not configured" in d["deliveries"][0]["detail"] and "no message was sent" in d["deliveries"][0]["detail"]


def test_reliable_match_sends_alert_text_without_biometrics(client, lena, sms):
    add_recipient(client)
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-01", lena)
    assert len(sms["requests"]) == 1
    req = sms["requests"][0]
    body = req["form"]["Body"]
    assert req["form"]["To"] == "+15551234567" and req["form"]["From"] == "+15550000000"
    assert "Ava Thornton" in body and "DEMO-1001" in body and "CAM-01" in body and "Riverside Campus" in body
    assert "similarity" in body and "not proof" in body
    assert "embedding" not in str(req).lower() and "secret-token" not in str(req["form"])
    d = deliveries(client, res["alert_id"])["deliveries"]
    assert d[0]["status"] == "sent" and d[0]["recipient"] == "Duty officer"
    assert "+1555" not in str(d)  # delivery log never shows the number


def test_name_can_be_left_out_of_messages(client, lena, sms, monkeypatch):
    monkeypatch.setattr(settings, "notify_include_name", False)
    add_recipient(client)
    enroll(client, "DEMO-1001", lena)
    recognize(client, "CAM-01", lena)
    body = sms["requests"][0]["form"]["Body"]
    assert "DEMO-1001" in body and "Ava" not in body


def test_provider_rejection_and_transport_errors_are_failed_not_sent(client, lena, sms):
    add_recipient(client)
    enroll(client, "DEMO-1001", lena)
    sms["code"] = 401
    a = recognize(client, "CAM-01", lena)
    sms["code"] = ConnectionError("network down")
    b = recognize(client, "CAM-02", lena)  # another camera: a new alert
    da, db_ = deliveries(client, a["alert_id"])["deliveries"], deliveries(client, b["alert_id"])["deliveries"]
    assert da[0]["status"] == "failed" and "401" in da[0]["detail"]
    assert db_[0]["status"] == "failed" and "ConnectionError" in db_[0]["detail"] and "secret" not in db_[0]["detail"]


# ---- unknown / uncertain faces never notify
def test_unknown_face_creates_no_alert_and_no_notification(client, lena, messi, relaxed_gates, sms):
    import cv2
    import numpy as np
    add_recipient(client)
    enroll(client, "DEMO-1001", lena)
    big = cv2.imencode(".jpg", cv2.resize(cv2.imdecode(np.frombuffer(messi, np.uint8), 1), None, fx=3, fy=3))[1].tobytes()
    res = recognize(client, "CAM-01", big)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res["alert_id"] is None
    assert sms["requests"] == []
    with sqlite3.connect(settings.database_path) as con:
        assert con.execute("select count(*) from notification_log").fetchone()[0] == 0


def test_uncertain_match_below_threshold_is_not_identified_or_notified(client, lena, sms, monkeypatch):
    add_recipient(client)
    enroll(client, "DEMO-1001", lena)
    import cv2
    import numpy as np
    variant = cv2.imencode(".jpg", cv2.resize(cv2.imdecode(np.frombuffer(lena, np.uint8), 1), None, fx=0.8, fy=0.8))[1].tobytes()
    monkeypatch.setattr(settings, "similarity_threshold", 0.99)  # a real variant (~0.9 similarity) now falls short
    res = recognize(client, "CAM-01", variant)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None and res["alert_id"] is None
    assert res["event"]["similarity"] is None and sms["requests"] == []


def test_unknown_face_alerts_option_never_sends_notifications(client, lena, sms, monkeypatch):
    monkeypatch.setattr(settings, "unknown_face_alerts", True)
    add_recipient(client)
    res = recognize(client, "CAM-01", lena)  # nobody enrolled: unknown
    assert res["outcome"] == "unrecognized" and res["alert_id"]  # a review item, only because the admin enabled it
    assert sms["requests"] == [] and deliveries(client, res["alert_id"])["deliveries"] == []


# ---- duplicate suppression, recipient filters
def test_duplicate_detections_send_one_notification(client, lena, sms):
    add_recipient(client)
    enroll(client, "DEMO-1001", lena)
    first = recognize(client, "CAM-01", lena)
    for _ in range(3):
        again = recognize(client, "CAM-01", lena)
        assert again["deduplicated"] and again["event"]["id"] == first["event"]["id"]
    assert len(sms["requests"]) == 1


def test_disabled_and_other_site_recipients_are_not_notified(client, lena, sms):
    other_site = next(b["id"] for b in client.get("/api/branches").json() if b["name"] == "Lakeview Campus")
    add_recipient(client, name="Off duty", enabled=False)
    add_recipient(client, name="Lakeview only", branch_ids=[other_site])
    add_recipient(client, name="Riverside", phone="+15557654321")
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, "CAM-01", lena)  # CAM-01 is at Riverside
    assert [r["form"]["To"] for r in sms["requests"]] == ["+15557654321"]
    assert [d["recipient"] for d in deliveries(client, res["alert_id"])["deliveries"]] == ["Riverside"]


# ---- recipient management
def test_recipient_phone_is_validated_encrypted_and_masked(client):
    assert client.post("/api/notifications/recipients", json={"name": "x", "phone": "0612345"}).status_code == 422
    assert client.post("/api/notifications/recipients", json={"name": "x"}).status_code == 422
    r = add_recipient(client)
    assert r["destination"] != "+15551234567" and r["destination"].endswith("567") and "*" in r["destination"]
    assert "+15551234567" not in client.get("/api/notifications/recipients").text
    with sqlite3.connect(settings.database_path) as con:
        raw = con.execute("select destination_enc from notification_recipients").fetchone()[0]
    assert raw.startswith("gAAAA") and "5551234567" not in raw
    u = client.put(f"/api/notifications/recipients/{r['id']}", json={"name": "Renamed", "enabled": False}).json()
    assert u["name"] == "Renamed" and u["enabled"] is False and u["destination"] == r["destination"]  # number kept
    assert client.delete(f"/api/notifications/recipients/{r['id']}").status_code == 200
    assert client.get("/api/notifications/recipients").json() == []


def test_only_administrators_manage_recipients(client):
    r = add_recipient(client)
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert rv.get("/api/notifications/recipients").status_code == 403
        assert rv.post("/api/notifications/recipients", json={"name": "x", "phone": "+15551234567"}).status_code == 403
        assert rv.delete(f"/api/notifications/recipients/{r['id']}").status_code == 403
        assert rv.get("/api/notifications/status").status_code == 403
    with TestClient(app) as anon:
        assert anon.get("/api/notifications/recipients").status_code == 401
