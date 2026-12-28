"""Far faces: the normal recognition pass is never changed, and a second look for distant faces only ADDS recognitions (never removes one).
Offline: a fixture photo is shrunk and pasted into a 2560x1440 frame; no camera, recorder or database is involved."""
import cv2
import numpy as np
import pytest

from app import face
from app.config import settings
from conftest import FIX


@pytest.fixture
def engine():
    e = face.FaceEngine()
    if not e.available:
        pytest.skip("face models are not installed")
    return e


@pytest.fixture
def lena_ref(engine, monkeypatch):
    monkeypatch.setattr(settings, "far_face_pass", False)
    img = cv2.imread(str(FIX / "lena.jpg"))
    a = [x for x in engine.analyze_all(img) if x.ok][0]
    return img, a.feature, a.box


def frame_with_face(img, box, face_w, size=(2560, 1440)):
    rng = np.random.default_rng(3)
    W, H = size
    bg = cv2.GaussianBlur(rng.normal(110, 18, (H, W, 3)).clip(0, 255).astype(np.uint8), (0, 0), 3)
    k = face_w / box[2]
    im = cv2.resize(img, (int(img.shape[1] * k), int(img.shape[0] * k)), interpolation=cv2.INTER_AREA)
    x, y = int(W * 0.45), int(H * 0.35)
    bg[y:y + im.shape[0], x:x + im.shape[1]] = im
    return bg


def far(monkeypatch, on):
    monkeypatch.setattr(settings, "far_face_pass", on)
    monkeypatch.setattr(settings, "detect_max_side", 960)
    monkeypatch.setattr(settings, "embed_from_original", False)
    monkeypatch.setattr(settings, "min_face_px", 80)
    monkeypatch.setattr(settings, "far_detect_max_side", 1600)
    monkeypatch.setattr(settings, "far_min_face_px", 40)


def test_the_normal_pass_is_not_changed_by_the_far_face_pass(engine, lena_ref, monkeypatch):
    img, ref, box = lena_ref
    fr = frame_with_face(img, box, 160)
    far(monkeypatch, False)
    before = engine.analyze_all(fr)
    far(monkeypatch, True)
    after = engine.analyze_all(fr)
    assert [a.ok for a in before] == [a.ok for a in after] and any(a.ok for a in after)
    for a, b in zip(before, after):
        assert a.box == b.box and a.reason == b.reason and a.face_px == b.face_px
        if a.ok:
            assert np.array_equal(a.feature, b.feature), "a face the normal pass recognises gets exactly the same identity data as before"


def test_a_distant_face_is_found_only_by_the_second_look_and_still_matches_the_person(engine, lena_ref, monkeypatch):
    img, ref, box = lena_ref
    fr = frame_with_face(img, box, 64)
    far(monkeypatch, False)
    assert not any(a.ok for a in engine.analyze_all(fr)), "without the second look a 64 px face is not recognised (as before)"
    far(monkeypatch, True)
    found = [a for a in engine.analyze_all(fr) if a.ok]
    assert found and float(np.dot(found[0].feature, ref)) > 0.7
    assert found[0].face_px >= 55, "its size is reported in pixels of the ORIGINAL frame"


def test_faces_below_the_far_minimum_are_still_rejected(engine, lena_ref, monkeypatch):
    img, ref, box = lena_ref
    far(monkeypatch, True)
    monkeypatch.setattr(settings, "far_min_face_px", 100)
    res = engine.analyze_all(frame_with_face(img, box, 64))
    assert not any(a.ok for a in res)


def test_a_frame_with_no_face_stays_a_no_face_result(engine, monkeypatch):
    far(monkeypatch, True)
    res = engine.analyze_all(np.full((1440, 2560, 3), 90, np.uint8))
    assert len(res) == 1 and not res[0].ok and res[0].reason == "no_face"


def test_the_far_face_pass_is_off_unless_it_is_configured():
    assert settings.far_face_pass is False or "FAR_FACE_PASS" in __import__("os").environ
