"""Face detection (YuNet) + identity embedding (SFace) via OpenCV's DNN module.

Embeddings are 128-d vectors compared by cosine similarity. A face *detection* alone never
produces an identity; identity requires an embedding match above the configured threshold.
Nothing in this module logs or persists images or embeddings.
"""
import struct
import threading
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from .config import settings

DET_MODEL = "face_detection_yunet_2023mar.onnx"
REC_MODEL = "face_recognition_sface_2021dec.onnx"
MAX_SIDE = 960  # the default; the value in use is settings.detect_max_side

REASONS = {
    "no_face": "No face detected.",
    "multiple_faces": "More than one face in frame; only one person at a time.",
    "face_too_small": "Face too small / too far from the camera.",
    "low_detection_score": "Face detection confidence too low.",
    "bad_lighting": "Lighting is too dark or too bright.",
    "too_blurry": "Image too blurry.",
    "not_frontal": "Face is not facing the camera.",
    "model_unavailable": "Face models are not installed.",
}


@dataclass
class FaceAnalysis:
    ok: bool
    reason: Optional[str] = None
    faces_detected: int = 0
    feature: Optional[np.ndarray] = field(default=None, repr=False)  # L2-normalised, never serialised
    det_score: Optional[float] = None
    face_px: Optional[int] = None  # face size in pixels of the ORIGINAL frame
    box: Optional[tuple[int, int, int, int]] = None  # x, y, w, h in the original frame (for tracking; never stored)

    @property
    def message(self) -> str:
        return REASONS.get(self.reason or "", "") if not self.ok else "OK"


def image_dims(data: bytes) -> Optional[tuple[int, int]]:
    """(width, height) read from a PNG/JPEG/WebP header without decoding pixels; None if not parseable."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return (w, h) if w and h else None
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8X":  # 24-bit little-endian (width-1, height-1)
                return (int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1)
            if kind == b"VP8L" and data[20] == 0x2F:
                b = int.from_bytes(data[21:25], "little")
                return ((b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1)
            if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
                w, h = struct.unpack("<HH", data[26:30])
                w, h = w & 0x3FFF, h & 0x3FFF
                return (w, h) if w and h else None
            return None
        if data[:3] == b"\xff\xd8\xff":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                m = data[i + 1]
                if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7 or m == 0xFF:
                    i += 1 if m == 0xFF else 2
                    continue
                if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return (w, h) if w and h else None
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    except struct.error:
        pass
    return None


def too_many_pixels(dims: Optional[tuple[int, int]]) -> bool:
    """Decompression-bomb guard from the header alone: a side over MAX_IMAGE_PX, or more than MAX_IMAGE_MEGAPIXELS in total."""
    return bool(dims) and (max(dims) > settings.max_image_px or dims[0] * dims[1] > settings.max_image_megapixels * 1_000_000)


def decode_image(data: bytes) -> Optional[np.ndarray]:
    dims = image_dims(data)
    if too_many_pixels(dims):  # refuse before allocating pixels
        return None
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img if img is not None and img.size else None


_REDUCED = {2: cv2.IMREAD_REDUCED_COLOR_2, 4: cv2.IMREAD_REDUCED_COLOR_4, 8: cv2.IMREAD_REDUCED_COLOR_8}


def decode_normalized(data: bytes, max_side: int) -> Optional[np.ndarray]:
    """Decode an uploaded photo with bounded memory and return it upright (the decoder applies the EXIF orientation) and no larger than `max_side`
    on its long side. A JPEG much larger than needed is decoded at 1/2, 1/4 or 1/8 size (the decoder skips detail that would be thrown away anyway);
    anything still larger is shrunk with area averaging. None when the header is unreadable, too large, or the content cannot be decoded."""
    dims = image_dims(data)
    if not dims or too_many_pixels(dims):
        return None
    flag = cv2.IMREAD_COLOR
    if data[:3] == b"\xff\xd8\xff":
        for f in (8, 4, 2):
            if max(dims) // f >= max_side:
                flag = _REDUCED[f]
                break
    img = cv2.imdecode(np.frombuffer(data, np.uint8), flag)
    if img is None or not img.size:
        return None
    h, w = img.shape[:2]
    s = max_side / max(h, w)
    if s < 1:
        img = cv2.resize(img, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA)
    return img


def to_bytes(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_bytes(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype=np.float32)


class FaceEngine:
    def __init__(self, models_dir=None):
        models_dir = models_dir or settings.models_dir
        self._lock = threading.Lock()
        self.available = False
        self.error = ""
        try:
            det, rec = models_dir / DET_MODEL, models_dir / REC_MODEL
            if not det.exists() or not rec.exists():
                raise FileNotFoundError("model files missing - run backend/scripts/download_models.py")
            self._det = cv2.FaceDetectorYN.create(str(det), "", (320, 320), 0.6, 0.3, 5000)
            self._rec = cv2.FaceRecognizerSF.create(str(rec), "")
            self.available = True
        except Exception as e:  # noqa: BLE001
            self.error = str(e)

    def analyze(self, img: np.ndarray, require_single: bool = False) -> FaceAnalysis:
        """Detect the largest face, apply quality gates, and compute its embedding."""
        if not self.available:
            return FaceAnalysis(False, "model_unavailable")
        h, w = img.shape[:2]
        full = img
        scale = min(1.0, settings.detect_max_side / max(h, w))
        if scale < 1.0:
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]
        with self._lock:
            self._det.setInputSize((w, h))
            _, faces = self._det.detect(img)
            if faces is None or len(faces) == 0:
                return FaceAnalysis(False, "no_face", 0)
            n = len(faces)
            areas = faces[:, 2] * faces[:, 3]
            face = faces[int(np.argmax(areas))]
            if require_single and n > 1:
                return FaceAnalysis(False, "multiple_faces", n)
            bad = self._quality(img, face, scale)
            score, px, box = float(face[14]), _orig_px(face, scale), _orig_box(face, scale)
            if bad:
                return FaceAnalysis(False, bad, n, det_score=score, face_px=px, box=box)
            aligned = self._align(img, full, face, scale)
            feat = self._rec.feature(aligned).flatten().astype(np.float32)
        norm = float(np.linalg.norm(feat))
        if norm == 0:
            return FaceAnalysis(False, "no_face", n)
        return FaceAnalysis(True, None, n, feat / norm, score, px, box)

    def analyze_all(self, img: np.ndarray, max_faces: int = 5) -> list[FaceAnalysis]:
        """Analyse every detected face (largest first), each with its own quality gates.

        Faces failing a gate come back with ok=False and are never embedded or matched. The normal pass is exactly what it always was. With FAR_FACE_PASS on, a frame in which
        that pass found no usable face gets a second look for distant faces; its result is used only if it finds one, so the second look can add recognitions but never remove any.
        """
        if not self.available:
            return [FaceAnalysis(False, "model_unavailable")]
        out = self._pass(img, max_faces, settings.detect_max_side, settings.embed_from_original, settings.min_face_px)
        if settings.far_face_pass and not any(a.ok for a in out) and (settings.far_detect_max_side > settings.detect_max_side or settings.far_min_face_px < settings.min_face_px):
            far = self._pass(img, max_faces, settings.far_detect_max_side, True, settings.far_min_face_px)
            if any(a.ok for a in far):
                return far
        return out

    def _pass(self, img: np.ndarray, max_faces: int, side: int, original: bool, min_px: int) -> list[FaceAnalysis]:
        h, w = img.shape[:2]
        full = img
        scale = min(1.0, side / max(h, w))
        if scale < 1.0:
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]
        out: list[FaceAnalysis] = []
        with self._lock:
            self._det.setInputSize((w, h))
            _, faces = self._det.detect(img)
            if faces is None or len(faces) == 0:
                return [FaceAnalysis(False, "no_face", 0)]
            n = len(faces)
            order = np.argsort(-(faces[:, 2] * faces[:, 3]))[:max_faces]
            for i in order:
                face = faces[int(i)]
                score, px, box = float(face[14]), _orig_px(face, scale), _orig_box(face, scale)
                bad = self._quality(img, face, scale, min_px)
                if bad:
                    out.append(FaceAnalysis(False, bad, n, det_score=score, face_px=px, box=box))
                    continue
                feat = self._rec.feature(self._align(img, full, face, scale, original)).flatten().astype(np.float32)
                norm = float(np.linalg.norm(feat))
                out.append(FaceAnalysis(norm > 0, None if norm > 0 else "no_face", n,
                                        feat / norm if norm > 0 else None, score, px, box))
        return out

    def _align(self, small: np.ndarray, full: np.ndarray, face: np.ndarray, scale: float, original: Optional[bool] = None) -> np.ndarray:
        """The aligned face crop the identity is computed from. With EMBED_FROM_ORIGINAL the crop is cut from the full-size frame (the detector's box and five landmarks
        are scaled back up), so a face that is only a few dozen pixels wide keeps the detail the shrunk copy has already lost."""
        if (settings.embed_from_original if original is None else original) and scale < 1.0:
            f = face.copy()
            f[:14] = f[:14] / scale
            return self._rec.alignCrop(full, f)
        return self._rec.alignCrop(small, face)

    def probe(self, img: np.ndarray) -> dict:
        """Explain a frame in which no face passed detection. Diagnostic only: the result never produces an identity,
        an event or an alert, and the real detector's thresholds are untouched. Holds numbers only, never pixels."""
        h, w = img.shape[:2]
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        b, g, r = (round(float(img[:, :, i].mean())) for i in range(3))
        info = {"width": w, "height": h, "channels": int(img.shape[2]) if img.ndim == 3 else 1, "brightness": round(float(gray.mean())),
                "contrast": round(float(gray.std())), "mean_bgr": [b, g, r], "weak_candidates": 0, "best_candidate_score": None,
                "found_when_rotated": None}
        if not self.available:
            return info
        try:  # would the REAL detector (unchanged thresholds) see a face if the picture were turned? numbers only
            hits = {}
            for label, code in (("90_cw", cv2.ROTATE_90_CLOCKWISE), ("180", cv2.ROTATE_180), ("90_ccw", cv2.ROTATE_90_COUNTERCLOCKWISE)):
                t = cv2.rotate(img, code)
                if max(t.shape[:2]) > MAX_SIDE:
                    k = MAX_SIDE / max(t.shape[:2])
                    t = cv2.resize(t, (int(t.shape[1] * k), int(t.shape[0] * k)), interpolation=cv2.INTER_AREA)
                with self._lock:
                    self._det.setInputSize((t.shape[1], t.shape[0]))
                    _, f = self._det.detect(t)
                if f is not None and len(f):
                    hits[label] = int(len(f))
            info["found_when_rotated"] = hits or None
        except Exception:  # noqa: BLE001
            pass
        try:
            scale = min(1.0, MAX_SIDE / max(h, w))
            small = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1.0 else img
            with self._lock:
                if not hasattr(self, "_weak"):  # same model, much lower score floor, used only to say "something face-like was seen"
                    self._weak = cv2.FaceDetectorYN.create(str(settings.models_dir / DET_MODEL), "", (320, 320), 0.2, 0.3, 50)
                self._weak.setInputSize((small.shape[1], small.shape[0]))
                _, found = self._weak.detect(small)
            if found is not None and len(found):
                info["weak_candidates"] = int(len(found))
                info["best_candidate_score"] = round(float(found[:, 14].max()), 2)
        except Exception:  # noqa: BLE001 - diagnostics must never break recognition
            pass
        return info

    @staticmethod
    def _quality(img: np.ndarray, face: np.ndarray, scale: float = 1.0, min_px: Optional[int] = None) -> Optional[str]:
        x, y, fw, fh = [int(v) for v in face[:4]]
        # MIN_FACE_PX is about how much detail the CAMERA captured, so it is measured in the original frame. Regression: it
        # was measured after the frame was shrunk for detection, so a 100 px face in a 1280-wide frame counted as 75 px.
        if _orig_px(face, scale) < (settings.min_face_px if min_px is None else min_px):
            return "face_too_small"
        if float(face[14]) < settings.min_det_score:
            return "low_detection_score"
        x0, y0 = max(x, 0), max(y, 0)
        crop = img[y0:y + fh, x0:x + fw]
        if crop.size == 0:
            return "no_face"
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        mean = float(gray.mean())
        if mean < 40 or mean > 220:
            return "bad_lighting"
        if float(cv2.Laplacian(gray, cv2.CV_64F).var()) < settings.min_sharpness:
            return "too_blurry"
        # landmarks: right eye, left eye, nose, right mouth, left mouth
        re_, le, nose = face[4:6], face[6:8], face[8:10]
        eye_dist = abs(le[0] - re_[0])
        if eye_dist < 1 or abs(nose[0] - (re_[0] + le[0]) / 2) / eye_dist > 0.4:
            return "not_frontal"
        return None


def _orig_px(face: np.ndarray, scale: float) -> int:
    return int(round(min(float(face[2]), float(face[3])) / scale))


def _orig_box(face: np.ndarray, scale: float) -> tuple[int, int, int, int]:
    return tuple(int(round(float(v) / scale)) for v in face[:4])  # type: ignore[return-value]


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


@dataclass
class MatchResult:
    student_id: Optional[int]  # None => no confident identity
    best_score: float  # best similarity seen (even if below threshold)
    ambiguous: bool = False


def match(feature: np.ndarray, templates: list[tuple[int, np.ndarray]],
          threshold: float, margin: float) -> MatchResult:
    """Best per-student cosine similarity; returns an identity only above threshold and unambiguous."""
    if not templates:
        return MatchResult(None, 0.0)
    best: dict[int, float] = {}
    for sid, vec in templates:
        s = cosine(feature, vec)
        if s > best.get(sid, -1.0):
            best[sid] = s
    ranked = sorted(best.items(), key=lambda kv: kv[1], reverse=True)
    top_id, top = ranked[0]
    if top < threshold:
        return MatchResult(None, top)
    if len(ranked) > 1 and top - ranked[1][1] < margin and ranked[1][1] >= threshold:
        return MatchResult(None, top, ambiguous=True)
    return MatchResult(top_id, top)


_engine: Optional[FaceEngine] = None


def get_engine() -> FaceEngine:
    global _engine
    if _engine is None:
        _engine = FaceEngine()
    return _engine

