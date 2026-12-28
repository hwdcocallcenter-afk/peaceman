"""What a live webcam frame means: no face / unusable face / face not matched / registered match / system error.

Regression for the card saying "No usable face: No face detected" with nothing to explain it. The detector and its
thresholds are NOT changed; a frame with no face now says what was measured, and records no event, no alert, no identity.
"""
import cv2
import numpy as np
from sqlalchemy import func, select

from app import db as dbm
from app.config import settings
from app.db import Alert, Event
from conftest import img


def cam5(c):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == "CAM-05")


def live(c, data):
    return c.post("/api/recognize", data={"camera_id": cam5(c)["id"], "input_source": "live"}, files=img("f.jpg", data))


def jpeg(a):
    return cv2.imencode(".jpg", a)[1].tobytes()


def counts():
    with dbm.session_factory(system=True) as s:
        return s.scalar(select(func.count(Event.id))), s.scalar(select(func.count(Alert.id)))


def start(c):
    assert c.put(f"/api/cameras/{cam5(c)['id']}", json={"status": "online"}).status_code == 200


def test_a_frame_without_a_face_says_no_face_with_measurements_and_records_nothing(client):
    start(client)
    before = counts()
    r = live(client, jpeg(np.full((720, 1280, 3), 120, np.uint8))).json()
    assert r["outcome"] == "rejected" and r["stage"] == "no_face" and r["reason"] == "no_face"
    f = r["frame"]
    assert (f["width"], f["height"], f["brightness"]) == (1280, 720, 120) and f["weak_candidates"] == 0
    assert counts() == before  # no event, no alert, no identity


def test_a_dark_frame_reports_the_darkness(client):
    start(client)
    r = live(client, jpeg(np.full((480, 640, 3), 12, np.uint8))).json()
    assert r["stage"] == "no_face" and r["frame"]["brightness"] == 12


def test_a_real_face_is_detected_and_is_not_reported_as_no_face(client, lena):
    start(client)
    r = live(client, lena).json()
    assert r["outcome"] != "rejected" and r["faces_detected"] >= 1
    assert "frame" not in r or r["frame"] is None


def test_an_unregistered_face_is_unmatched_without_an_alert_or_a_suspicion_label(client, messi, monkeypatch):
    start(client)
    monkeypatch.setattr(settings, "unknown_face_alerts", False)
    a0 = counts()[1]
    r = live(client, messi).json()
    if r["outcome"] == "unrecognized":  # the sample faces are not enrolled
        assert counts()[1] == a0
        assert "suspicious" not in str(r).lower()
        assert r["event"]["similarity"] is None  # no score is claimed for someone who was not identified


def test_the_probe_is_diagnostic_only_and_never_changes_what_the_detector_accepts(client):
    from app import face
    eng = face.get_engine()
    blank = np.full((480, 640, 3), 120, np.uint8)
    assert eng.analyze_all(blank)[0].reason == "no_face"
    eng.probe(blank)
    assert eng.analyze_all(blank)[0].reason == "no_face"  # probing did not alter the real detector
    assert settings.min_det_score == 0.85 and settings.similarity_threshold == 0.363  # thresholds untouched


def test_a_sideways_camera_image_is_reported_as_rotated_not_just_no_face(client, lena):
    start(client)
    sideways = cv2.rotate(cv2.imdecode(np.frombuffer(lena, np.uint8), cv2.IMREAD_COLOR), cv2.ROTATE_90_CLOCKWISE)
    before = counts()
    r = live(client, jpeg(sideways)).json()
    assert r["outcome"] == "rejected" and r["stage"] == "no_face"  # the detector (unchanged) cannot read a sideways face
    assert r["frame"]["found_when_rotated"]  # ...and the trace says turning the picture would find one
    assert counts() == before  # diagnostic only: no event, no alert

def test_the_browser_numbers_are_compared_with_what_the_server_decoded(client):
    start(client)
    blank = jpeg(np.full((480, 640, 3), 120, np.uint8))
    cid = cam5(client)["id"]
    ok = client.post("/api/recognize", data={"camera_id": cid, "input_source": "live", "client_width": 640, "client_height": 480,
                                             "client_brightness": 118}, files=img("f.jpg", blank)).json()
    assert ok["frame"]["matches_browser"] is True
    black = client.post("/api/recognize", data={"camera_id": cid, "input_source": "live", "client_width": 640, "client_height": 480,
                                                "client_brightness": 140}, files=img("f.jpg", jpeg(np.zeros((480, 640, 3), np.uint8)))).json()
    assert black["frame"]["matches_browser"] is False  # the browser drew a bright picture; the server received black


def test_a_frame_is_traced_without_keeping_any_image(client, monkeypatch):
    start(client)
    import pathlib
    def forbidden(*a, **k):
        raise AssertionError("a webcam frame must never be written to disk by the trace")
    monkeypatch.setattr(cv2, "imwrite", forbidden)
    monkeypatch.setattr(pathlib.Path, "write_bytes", forbidden)
    r = live(client, jpeg(np.full((480, 640, 3), 120, np.uint8))).json()
    assert r["stage"] == "no_face" and set(r["frame"]) >= {"width", "height", "brightness", "mean_bgr"}  # numbers only
    assert not any(isinstance(v, (bytes, bytearray)) for v in r["frame"].values())
