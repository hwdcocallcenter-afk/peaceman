"""The wipe-and-reseed endpoint must never erase a real installation by accident."""
from app.config import settings
from test_camera_setup import camera


def test_demo_reset_is_refused_by_default_and_changes_nothing(client):
    assert settings.allow_demo_reset is False
    students = len(client.get("/api/students").json())
    cams = [c["code"] for c in client.get("/api/cameras").json()]
    r = client.post("/api/admin/reset-demo")
    assert r.status_code == 403 and "disabled" in r.json()["detail"]
    assert len(client.get("/api/students").json()) == students and [c["code"] for c in client.get("/api/cameras").json()] == cams
    assert camera(client, "CAM-01")["code"] == "CAM-01"


def test_demo_reset_still_works_on_a_machine_that_enables_it(client, monkeypatch):
    monkeypatch.setattr(settings, "allow_demo_reset", True)
    assert client.post("/api/admin/reset-demo").status_code == 200
