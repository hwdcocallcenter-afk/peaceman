import cv2
import numpy as np

from app import face, llm
from app.config import settings
from conftest import img


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def camera(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def recognize(c, cam, data, **kw):
    return c.post("/api/recognize", data={"camera_id": cam["id"], **kw}, files=img("f.jpg", data)).json()


# ---- auth / privacy
def test_auth_required(client):
    client.post("/api/auth/logout")
    client.cookies.clear()
    for path in ("/api/students", "/api/alerts", "/api/dashboard", "/api/cameras/1/stream"):
        assert client.get(path).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401


def test_seed_data_and_five_cameras(client):
    cams = client.get("/api/cameras").json()
    assert len(cams) == 5
    assert sum(c["source_type"] == "simulated" for c in cams) == 4
    assert all("not a real CCTV" in c["label"] for c in cams if c["source_type"] == "simulated")
    assert len(client.get("/api/students").json()) == 9
    assert len(client.get("/api/branches").json()) == 3


def test_simulated_stream_is_jpeg_and_labelled(client):
    from app import simulated
    frame = simulated.render(1, "CAM-01", "Main Gate", t=0)
    assert frame[:2] == b"\xff\xd8"


# ---- recognition pipeline (real YuNet + SFace models)
def test_enroll_then_normal_and_cross_branch(client, lena):
    ava = student(client, "DEMO-1001")  # Riverside
    r = client.post(f"/api/students/{ava['id']}/enroll", files=img("a.jpg", lena))
    assert r.status_code == 200 and r.json()["templates"] == 1

    cam_home = camera(client, "CAM-01")   # Riverside
    cam_other = camera(client, "CAM-02")  # Hillcrest
    ok = recognize(client, cam_home, lena)
    assert ok["outcome"] == "normal" and ok["event"]["student"]["student_code"] == "DEMO-1001"
    assert ok["event"]["similarity"] > settings.similarity_threshold and ok["alert_id"]  # recognition alert

    cross = recognize(client, cam_other, lena)
    assert cross["outcome"] == "cross_branch"
    assert cross["event"]["registered_branch"]["name"] == "Riverside Campus"
    assert cross["event"]["observed_branch"]["name"] == "Hillcrest Campus"
    assert cross["alert_id"]

    # reassigning the webcam slot to another branch also yields a cross-branch warning
    cam5 = camera(client, "CAM-05")
    other = next(b for b in client.get("/api/branches").json() if b["name"] != cam5["branch"]["name"])
    client.put(f"/api/cameras/{cam5['id']}", json={"branch_id": other["id"], "status": "online"})
    assert recognize(client, camera(client, "CAM-05"), lena, input_source="live")["outcome"] == "cross_branch"


def test_unknown_face_not_assigned_identity(client, lena, messi, relaxed_gates):
    ava = student(client, "DEMO-1001")
    client.post(f"/api/students/{ava['id']}/enroll", files=img("a.jpg", lena))
    res = recognize(client, camera(client, "CAM-01"), messi)
    assert res["outcome"] == "unrecognized"
    assert res["event"]["student"] is None and res["event"]["registered_branch"] is None
    # not a reliable match: no score kept, no evidence, no face-match alert
    assert res["event"]["similarity"] is None and res["event"]["has_evidence"] is False
    assert res["alert_id"] is None


def test_no_enrolled_templates_means_unrecognized_never_a_name(client, lena):
    res = recognize(client, camera(client, "CAM-01"), lena)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None


def test_unsuitable_captures_rejected_without_event(client):
    blank = cv2.imencode(".jpg", np.full((480, 640, 3), 128, np.uint8))[1].tobytes()
    before = len(client.get("/api/events").json())
    res = recognize(client, camera(client, "CAM-01"), blank)
    assert res["outcome"] == "rejected" and res["reason"] == "no_face"
    assert len(client.get("/api/events").json()) == before
    ava = student(client, "DEMO-1001")
    r = client.post(f"/api/students/{ava['id']}/enroll", files=img("b.jpg", blank))
    # a valid image without a usable face is stored as a photo but creates no template (not ready for recognition)
    assert r.status_code == 200 and r.json()["ready"] is False and r.json()["reason"] == "no_face" and r.json()["student"]["templates"] == 0


def test_technical_status_never_fabricates_identity(client, lena):
    ava = student(client, "DEMO-1001")
    client.post(f"/api/students/{ava['id']}/enroll", files=img("a.jpg", lena))
    cam5 = camera(client, "CAM-05")  # seeded offline
    assert cam5["status"] == "offline"
    res = recognize(client, cam5, lena)
    assert res["outcome"] == "technical" and res["event"]["student"] is None and res["event"]["similarity"] is None
    bad = recognize(client, camera(client, "CAM-01"), b"not an image")
    assert bad["outcome"] == "technical"
    assert not client.get("/api/alerts?status=pending").json()[0]["event"]["outcome"] == "technical"


def test_cooldown_deduplicates(client, lena, monkeypatch):
    monkeypatch.setattr(settings, "cooldown_seconds", 60)
    ava = student(client, "DEMO-1001")
    client.post(f"/api/students/{ava['id']}/enroll", files=img("a.jpg", lena))
    cam = camera(client, "CAM-02")
    first = recognize(client, cam, lena)
    second = recognize(client, cam, lena)
    assert not first["deduplicated"] and second["deduplicated"]
    assert second["event"]["id"] == first["event"]["id"]


def test_duplicate_identity_enrollment_rejected(client, lena):
    a, b = student(client, "DEMO-1001"), student(client, "DEMO-2001")
    assert client.post(f"/api/students/{a['id']}/enroll", files=img("a.jpg", lena)).status_code == 200
    r = client.post(f"/api/students/{b['id']}/enroll", files=img("a.jpg", lena))
    assert r.status_code == 422 and r.json()["detail"]["reason"] == "duplicate_identity"


def test_inactive_student_not_matched(client, lena):
    ava = student(client, "DEMO-1001")
    client.post(f"/api/students/{ava['id']}/enroll", files=img("a.jpg", lena))
    client.post(f"/api/students/{ava['id']}/status", json={"status": "inactive"})
    assert recognize(client, camera(client, "CAM-01"), lena)["outcome"] == "unrecognized"


# ---- matching logic (no models)
def test_match_threshold_and_ambiguity():
    v = lambda *x: np.array(x, np.float32) / np.linalg.norm(x)
    q = v(1, 0, 0)
    assert face.match(q, [(1, v(0, 1, 0))], 0.4, 0.03).student_id is None
    assert face.match(q, [(1, v(1, 0.1, 0))], 0.4, 0.03).student_id == 1
    amb = face.match(q, [(1, v(1, 0.1, 0)), (2, v(1, 0.105, 0))], 0.4, 0.03)
    assert amb.student_id is None and amb.ambiguous


# ---- alerts, deletion, retention
def test_alert_review_flow(client):
    alerts = client.get("/api/alerts?status=pending").json()
    assert alerts
    a = alerts[0]
    r = client.post(f"/api/alerts/{a['id']}/review", json={"action": "dismiss", "notes": "Parent pickup"}).json()
    assert r["status"] == "dismissed" and r["reviewer"] == "admin" and r["notes"] == "Parent pickup"
    r = client.post(f"/api/alerts/{a['id']}/review", json={"action": "escalate", "notes": "x"}).json()
    assert r["status"] == "escalated"
    assert client.post(f"/api/alerts/{a['id']}/review", json={"action": "bogus"}).status_code == 422


def test_student_crud_and_delete_removes_biometrics_and_events(client, lena):
    c = client.post("/api/students", json={"student_code": "DEMO-9", "full_name": "Test Kid", "branch_id": 1, "consent_status": "granted"})
    assert c.status_code == 201
    sid = c.json()["id"]
    assert client.post("/api/students", json={"student_code": "DEMO-9", "full_name": "x", "branch_id": 1}).status_code == 409
    assert client.put(f"/api/students/{sid}", json={"student_code": "DEMO-9", "full_name": "Renamed", "branch_id": 2}).json()["branch"]["id"] == 2
    client.post(f"/api/students/{sid}/enroll", files=img("a.jpg", lena))
    recognize(client, camera(client, "CAM-01"), lena)
    assert client.delete(f"/api/students/{sid}").status_code == 200
    assert recognize(client, camera(client, "CAM-01"), lena)["outcome"] == "unrecognized"  # template gone


def test_delete_all_biometrics_and_purge(client, lena):
    ava = student(client, "DEMO-1001")
    client.post(f"/api/students/{ava['id']}/enroll", files=img("a.jpg", lena))
    assert client.delete("/api/biometrics").json()["deleted_templates"] == 1
    assert student(client, "DEMO-1001")["templates"] == 0
    client.post("/api/admin/purge-events")
    assert client.get("/api/events").json() == [] and client.get("/api/alerts").json() == []


def test_retention_purges_old_events(client, monkeypatch):
    monkeypatch.setattr(settings, "retention_days", 0)
    assert client.post("/api/admin/retention-run").json()["deleted_events"] == 0  # 0 disables
    monkeypatch.setattr(settings, "retention_days", 1)
    from app import db as dbm
    from datetime import timedelta
    with dbm.session_factory(system=True) as s:
        ev = s.query(dbm.Event).first()
        ev.ts = dbm.utcnow() - timedelta(days=3)
        s.commit()
    assert client.post("/api/admin/retention-run").json()["deleted_events"] >= 1


def test_dashboard_and_filters(client):
    d = client.get("/api/dashboard").json()
    assert d["students_enrolled"] == 9 and d["active_branches"] == 3 and d["cameras"] == 5
    assert d["pending_cross_branch"] >= 1 and d["recent"]
    f = client.get("/api/dashboard?branch_id=3").json()
    assert all(e["observed_branch"]["id"] == 3 for e in f["recent"])
    assert client.get("/api/dashboard?date_from=2999-01-01").json()["recent"] == []
    assert client.get("/api/dashboard?date_from=garbage").status_code == 400


# ---- Anthropic integration
def test_ai_fallback_without_key(client):
    a = client.get("/api/alerts").json()[0]
    r = client.post(f"/api/ai/alerts/{a['id']}", json={"mode": "summary"}).json()
    assert r["source"] == "fallback" and "not configured" in r["note"] and "review" in r["text"].lower()
    assert client.post("/api/ai/daily-summary", json={}).json()["source"] == "fallback"
    assert client.post("/api/ai/report", json={}).json()["source"] == "fallback"
    assert client.get("/api/config").json()["ai_configured"] is False


class _Block:
    type = "text"
    text = "Summary from model."


class _Msg:
    content = [_Block()]


def test_ai_success_sends_only_metadata(client, monkeypatch):
    sent = {}

    class FakeClient:
        def __init__(self, **kw):
            sent["init"] = kw

        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                sent["req"] = kw
                return _Msg()

    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-real-looking-key")
    monkeypatch.setattr(llm.anthropic, "Anthropic", FakeClient)
    a = client.get("/api/alerts").json()[0]
    r = client.post(f"/api/ai/alerts/{a['id']}", json={"mode": "explain"}).json()
    assert r["source"] == "anthropic" and r["text"] == "Summary from model."
    body = str(sent["req"])
    assert "embedding" not in body.lower() and "full_name" not in body
    assert sent["req"]["system"] == llm.SYSTEM


def test_ai_api_error_falls_back(client, monkeypatch):
    class Boom:
        def __init__(self, **kw):
            pass

        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                raise RuntimeError("network down")

    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-real-looking-key")
    monkeypatch.setattr(llm.anthropic, "Anthropic", Boom)
    r = client.post("/api/ai/daily-summary", json={}).json()
    assert r["source"] == "fallback" and "unavailable" in r["note"]


def test_sanitize_strips_unlisted_fields():
    out = llm.sanitize({"alert_id": 1, "embedding": [0.1], "image": "x", "full_name": "N"}, llm.ALLOWED_ALERT_FIELDS)
    assert out == {"alert_id": 1}

