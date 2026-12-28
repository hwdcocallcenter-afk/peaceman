"""Standing and walking people: SIMULATED scenarios built from the test photo (no real camera is involved).

Each "frame" is a 1280x720 picture with the face pasted at a position and size, optionally with horizontal motion blur, a
small head tilt, dimmer light or the face hidden. Conditions were calibrated against the UNCHANGED quality gates and the
UNCHANGED 0.363 threshold: blur 9-15 px still matches, blur 25 px is "too blurry", blur 41 px fails detection confidence,
light x0.3 is "bad lighting", a hidden face is "no face". These tests prove the pipeline logic, not real-world accuracy.
"""
import socket
import time
import urllib.request

import cv2
import numpy as np
import pytest

from app import facetrack, service
from app.config import settings
from conftest import img

FPS_STEP = 0.25  # seconds between frames at the new default of 4 analysed frames per second


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 10_000.0}
    monkeypatch.setattr(service, "_clock", lambda: t["now"])
    return t


@pytest.fixture
def two(monkeypatch):
    monkeypatch.setattr(settings, "match_confirm_frames", 2)  # the shipped default


@pytest.fixture
def faces(lena, messi):
    dec = lambda b: cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)  # noqa: E731
    m = dec(messi)
    return {"lena": (dec(lena), 145.0), "messi": (cv2.resize(m, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC), None)}


def paste(canvas, src, src_face_px, cx, cy, px, rot=0.0):
    k = px / src_face_px
    f = cv2.resize(src, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    if rot:
        h, w = f.shape[:2]
        f = cv2.warpAffine(f, cv2.getRotationMatrix2D((w / 2, h / 2), rot, 1.0), (w, h), borderMode=cv2.BORDER_REPLICATE)
    h, w = f.shape[:2]
    x0, y0 = int(cx - w / 2), int(cy - h / 2)
    xa, ya, xb, yb = max(x0, 0), max(y0, 0), min(x0 + w, canvas.shape[1]), min(y0 + h, canvas.shape[0])
    canvas[ya:yb, xa:xb] = f[ya - y0:yb - y0, xa - x0:xb - x0]


def frame(people, blur=0, gain=1.0, hide=None):
    """people: list of (src, src_face_px, cx, cy, px, rot)."""
    c = np.full((720, 1280, 3), 95, np.uint8)
    for p in people:
        paste(c, *p)
    if blur:
        k = np.zeros((blur, blur), np.float32)
        k[blur // 2, :] = 1.0 / blur
        c = cv2.filter2D(c, -1, k)
    if gain != 1.0:
        c = np.clip(c.astype(np.float32) * gain, 0, 255).astype(np.uint8)
    if hide is not None:
        x, w = hide
        c[:, max(0, x - w):x + w] = 95
    return cv2.imencode(".jpg", c, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()


def cam_id(c, code="CAM-01"):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)["id"]


def send(c, data, code="CAM-01"):
    return c.post("/api/recognize", data={"camera_id": cam_id(c, code), "input_source": "live"}, files=img("f.jpg", data)).json()


def enroll(c, student_code, data):
    s = next(s for s in c.get("/api/students").json() if s["student_code"] == student_code)
    r = c.post(f"/api/students/{s['id']}/enroll", files=img("a.jpg", data))
    assert r.status_code == 200, r.text
    return s


def alerts_for(c, student_code):
    return [a for a in c.get("/api/alerts").json() if (a["event"]["student"] or {}).get("student_code") == student_code]


def walk(src, src_px, n=6, x0=220, x1=1060, px0=130, px1=170, rot=(0, 6, -6, 8, -4, 0)):
    """A person crossing the view left to right, getting a little closer, head moving slightly."""
    for i in range(n):
        t = i / (n - 1)
        yield (src, src_px, x0 + (x1 - x0) * t, 360 + 25 * np.sin(i), px0 + (px1 - px0) * t, rot[i % len(rot)])


def run(c, clock, frames, code="CAM-01"):
    out = []
    for f in frames:
        out.append(send(c, f, code))
        clock["now"] += FPS_STEP
    return out


def story(r):
    """Readable per-frame summary for assertion messages."""
    return [(x["outcome"], [(t["track"], t["status"], t["frames_matched"], t["quality"]) for t in x.get("tracks", [])]) for x in r]


def names_shown(r):
    return [t["student_code"] for t in r.get("tracks", []) if t["student_code"]]


# ---------------------------------------------------------------- standing still
def test_standing_person_is_confirmed_on_the_second_frame_with_one_alert(client, lena, faces, clock, two):
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    still = frame([(src, px, 640, 360, 150, 0)])
    r = run(client, clock, [still] * 5)
    assert r[0]["outcome"] == "pending" and names_shown(r[0]) == [] and r[0]["tracks"][0]["status"] == "recognizing"
    assert r[1]["outcome"] == "normal" and names_shown(r[1]) == ["DEMO-1001"]
    assert all(x["deduplicated"] for x in r[2:]) and all(names_shown(x) == ["DEMO-1001"] for x in r[2:])
    assert len({x["tracks"][0]["track"] for x in r}) == 1 and len(alerts_for(client, "DEMO-1001")) == 1


# ---------------------------------------------------------------- walking
def test_walking_person_crossing_the_view_is_confirmed_once_with_one_track(client, lena, faces, clock, two):
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    r = run(client, clock, [frame([p]) for p in walk(src, px, px0=120)])
    assert len({x["tracks"][0]["track"] for x in r}) == 1, story(r)  # the same face followed across 840 px of movement
    # Frame 0 (face 120 px at the edge) scores 0.33 against the enrolled photo: below 0.363, so it is NOT a match and
    # names nobody; it still starts the track. Frames 1 and 2 match, so the person is confirmed on frame 2 (0.5 s).
    assert r[0]["outcome"] == "unrecognized" and names_shown(r[0]) == [], story(r)
    first = next(i for i, x in enumerate(r) if x["outcome"] in ("normal", "cross_branch"))
    assert first == 2, story(r)
    assert all(names_shown(x) == [] for x in r[:first])  # no name before confirmation
    assert len(alerts_for(client, "DEMO-1001")) == 1


def test_motion_blurred_and_dim_frames_keep_the_track_alive_without_resetting_the_evidence(client, lena, faces, clock, two):
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    steps = list(walk(src, px))
    frames = [frame([steps[0]]),                 # usable: 1/2
              frame([steps[1]], blur=25),        # too blurry: no evidence, track kept
              frame([steps[2]], gain=0.3),       # too dark: no evidence, track kept
              frame([steps[3]], blur=15)]        # blurred but usable: 2/2 -> confirmed
    r = run(client, clock, frames)
    assert r[0]["outcome"] == "pending"
    assert r[1]["outcome"] == "rejected" and r[1]["tracks"][0]["quality"] == "too_blurry" and r[1]["tracks"][0]["status"] == "recognizing"
    assert r[2]["outcome"] == "rejected" and r[2]["tracks"][0]["quality"] == "bad_lighting"
    assert r[3]["outcome"] in ("normal", "cross_branch") and names_shown(r[3]) == ["DEMO-1001"]
    assert len({x["tracks"][0]["track"] for x in r}) == 1


def test_a_briefly_hidden_face_does_not_lose_the_person(client, lena, faces, clock, two):
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    steps = list(walk(src, px))
    r = run(client, clock, [frame([steps[0]]), frame([steps[1]], hide=(int(steps[1][2]), 200)), frame([steps[2]])])
    assert r[1]["outcome"] == "rejected" and r[1]["stage"] == "no_face"  # nothing to see while hidden
    assert r[2]["outcome"] in ("normal", "cross_branch") and r[2]["tracks"][0]["track"] == r[0]["tracks"][0]["track"]


def test_a_person_who_walks_past_too_fast_to_be_sure_is_never_named(client, lena, faces, clock, two):
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    steps = list(walk(src, px, n=4))
    r = run(client, clock, [frame([steps[0]]), frame([steps[1]], blur=41), frame([steps[2]], blur=25), frame([steps[3]], blur=41)])
    assert [x["outcome"] for x in r] == ["pending", "rejected", "rejected", "rejected"]
    assert all(names_shown(x) == [] for x in r) and alerts_for(client, "DEMO-1001") == []  # one good frame is not enough


# ---------------------------------------------------------------- unknown, consent, two people
def test_an_unknown_walker_is_shown_as_unknown_never_named_and_never_alerted(client, lena, faces, clock, two, relaxed_gates):
    enroll(client, "DEMO-1001", lena)
    src = faces["messi"][0]
    m_px = service.face.get_engine().analyze_all(src)[0].face_px
    r = run(client, clock, [frame([p]) for p in walk(src, m_px, n=4, px0=130, px1=160)])
    assert all(names_shown(x) == [] for x in r)
    assert r[-1]["tracks"][0]["status"] == "unknown" and "suspicious" not in str(r).lower()
    assert all(x.get("alert_id") is None for x in r)


def test_withdrawn_consent_hides_the_name_even_for_a_track_confirmed_moments_ago(client, lena, faces, clock, two):
    s = enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    still = frame([(src, px, 640, 360, 150, 0)])
    assert names_shown(run(client, clock, [still, still])[-1]) == ["DEMO-1001"]
    before = len(client.get("/api/alerts").json())
    full = next(x for x in client.get("/api/students").json() if x["student_code"] == "DEMO-1001")
    assert client.put(f"/api/students/{s['id']}", json={"student_code": full["student_code"], "full_name": full["full_name"],
                                                        "branch_id": full["branch"]["id"], "consent_status": "withdrawn"}).status_code == 200
    after = run(client, clock, [still, still, still])
    assert all(names_shown(x) == [] for x in after), story(after)
    assert all(x.get("alert_id") is None for x in after)  # no new alert
    assert len(client.get("/api/alerts").json()) <= before  # (the withdrawn person's earlier alert is hidden from the list)


def head(src):
    """Crop a photo to one person's head and shoulders, so two people can share one frame without covering each other."""
    a = service.face.get_engine().analyze_all(src)[0]
    x, y, w, h = a.box
    m = int(0.6 * max(w, h))
    crop = src[max(0, y - m):y + h + m, max(0, x - m):x + w + m].copy()
    return crop, float(a.face_px)


def test_two_people_crossing_keep_their_own_identities(client, lena, faces, clock, two, relaxed_gates):
    enroll(client, "DEMO-1001", lena)
    m_src, m_px = head(faces["messi"][0])
    enroll(client, "DEMO-2001", cv2.imencode(".jpg", faces["messi"][0])[1].tobytes())
    l_src, l_px = head(faces["lena"][0])
    frames = []
    for i in range(5):  # A walks right, B walks left; they pass each other in the middle
        t = i / 4
        frames.append(frame([(l_src, l_px, 200 + 880 * t, 300, 140, 0), (m_src, m_px, 1080 - 880 * t, 470, 140, 0)]))
    r = run(client, clock, frames)
    by_track: dict[int, set] = {}
    for x in r:
        for t in x["tracks"]:
            if t["student_code"]:
                by_track.setdefault(t["track"], set()).add(t["student_code"])
    assert sorted(c for s in by_track.values() for c in s) == ["DEMO-1001", "DEMO-2001"], story(r)
    assert all(len(s) == 1 for s in by_track.values())  # no track ever showed two different people
    assert len(alerts_for(client, "DEMO-1001")) == 1 and len(alerts_for(client, "DEMO-2001")) == 1


# ---------------------------------------------------------------- face size, enrollment, privacy, speed
def test_regression_face_size_is_measured_in_the_original_frame(client, lena, faces):
    from app import face
    src, px = faces["lena"]
    c = np.full((720, 1280, 3), 95, np.uint8)
    paste(c, src, px, 640, 360, 95)
    a = face.get_engine().analyze_all(c)[0]
    assert a.ok and 85 <= a.face_px <= 105  # a ~95 px face counts as ~95 px (it was measured as ~70 px and rejected)
    assert settings.min_face_px == 80  # the minimum itself is unchanged


def test_an_extra_enrollment_photo_must_be_the_same_person(client, lena, messi):
    s = enroll(client, "DEMO-1001", lena)
    tilted = cv2.imdecode(np.frombuffer(lena, np.uint8), cv2.IMREAD_COLOR)
    tilted = cv2.warpAffine(tilted, cv2.getRotationMatrix2D((256, 256), 8, 1.0), (512, 512), borderMode=cv2.BORDER_REPLICATE)
    ok = client.post(f"/api/students/{s['id']}/enroll", files=img("b.jpg", cv2.imencode(".jpg", tilted)[1].tobytes()))
    assert ok.status_code == 200 and ok.json()["templates"] == 2
    big = cv2.resize(cv2.imdecode(np.frombuffer(messi, np.uint8), 1), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    other = client.post(f"/api/students/{s['id']}/enroll", files=img("c.jpg", cv2.imencode(".jpg", big)[1].tobytes()))
    assert other.status_code != 200 and "does not match this person's existing photos" in other.text


def test_walking_recognition_contacts_no_external_service(client, lena, faces, clock, two, monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("recognition tried to contact the network")
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(urllib.request, "urlopen", blocked)
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    r = run(client, clock, [frame([p]) for p in walk(src, px, n=3)])
    assert any(x["outcome"] in ("normal", "cross_branch") for x in r)


def test_per_frame_latency_on_this_computer(client, lena, faces, clock, two):
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    f = frame([(src, px, 640, 360, 150, 0)])
    send(client, f)  # warm-up
    t0 = time.perf_counter()
    for _ in range(8):
        send(client, f)
        clock["now"] += FPS_STEP
    per = (time.perf_counter() - t0) / 8
    print(f"\nSIMULATED end-to-end /api/recognize latency on this computer: {per * 1000:.0f} ms per 1280x720 frame")
    assert per < 1.0 / max(settings.process_fps, 1) + 0.25  # keeps up with the analysis rate with margin


def test_tracks_are_forgotten_after_the_presence_gap(client, lena, faces, clock, two):
    enroll(client, "DEMO-1001", lena)
    src, px = faces["lena"]
    a = send(client, frame([(src, px, 640, 360, 150, 0)]))
    clock["now"] += settings.presence_gap_seconds + 1
    b = send(client, frame([(src, px, 640, 360, 150, 0)]))
    assert a["tracks"][0]["track"] != b["tracks"][0]["track"] and b["outcome"] == "pending"
    assert len(facetrack._tracks[cam_id(client)]) == 1  # the old track (and its embedding) was dropped
