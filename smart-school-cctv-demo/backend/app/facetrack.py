"""Face tracking across consecutive frames, so evidence for an identity is combined over a short visit instead of being
decided from a single frame. In memory only: nothing here is written to disk, logged or sent anywhere, and a track's
embedding is dropped when the track ends.

A detected face joins an existing track when it is clearly the same face (embedding similarity) or, when no embedding is
available (a blurry or turned frame), when it is close to where the track's face was. Identity evidence is a count of
frames in which the face matched the SAME registered person above the approved threshold; frames with no usable face keep
the track alive but add no evidence, and a match to a DIFFERENT person in the same track restarts the count, so evidence is
never carried from one person to another. Nothing in this module lowers or changes any recognition threshold.

The module-level functions are the live-camera tracker (wall clock, presence gap from settings). A `Tracker` of its own is
used for a recorded-video analysis, where time is the VIDEO's time and the gap follows the sampling interval.
"""
import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from . import face
from .config import settings

SAME_FACE_SIM = 0.5     # embeddings this similar are the same face (different people score far lower with SFace)
DIFFERENT_FACE_SIM = 0.2  # below this the faces are clearly different: never joined by position alone
NEAR = 1.6              # a face whose centre moved less than this many face-widths since the last frame may be the same face
MAX_TRACKS_PER_CAMERA = 20

_clock = time.monotonic
_ids = itertools.count(1)


@dataclass
class Track:
    id: int
    cam: int
    box: tuple[int, int, int, int]
    last: float
    first: float = 0.0
    vec: Optional[np.ndarray] = field(default=None, repr=False)  # latest usable embedding (memory only)
    candidate: Optional[int] = None   # registered person this face currently matches
    votes: int = 0                    # frames matching `candidate` since the last disagreement
    best: float = 0.0                 # best similarity seen for `candidate` (diagnostic, never stored)
    usable: int = 0                   # frames with a usable face
    seen: int = 0                     # frames in which the face was detected at all
    confirmed: Optional[int] = None   # person confirmed for this track (enough agreeing frames)


def _centre_distance(a: tuple, b: tuple) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    d = ((ax + aw / 2 - bx - bw / 2) ** 2 + (ay + ah / 2 - by - bh / 2) ** 2) ** 0.5
    return d / max(aw, bw, 1)


def _fit(t: Track, a: face.FaceAnalysis) -> Optional[float]:
    """How well a detection fits a track (higher is better), or None if it must not join it."""
    if a.box is None:
        return None
    sim = face.cosine(a.feature, t.vec) if a.feature is not None and t.vec is not None else None
    if sim is not None and sim >= SAME_FACE_SIM:
        return 2.0 + sim  # clearly the same face, wherever it moved
    if sim is not None and sim < DIFFERENT_FACE_SIM:
        return None       # clearly a different face, even if it is standing in the same place
    d = _centre_distance(t.box, a.box)
    return 1.0 / (1.0 + d) if d <= NEAR else None


class Tracker:
    def __init__(self, gap: Callable[[], float], clock: Callable[[], float] = time.monotonic):
        self._gap, self._clock = gap, clock
        self._lock = threading.Lock()
        self.tracks: dict[int, list[Track]] = {}
        self.ids = itertools.count(1)  # per tracker: a tracker restored from a checkpoint continues after the highest saved id

    def reset(self) -> None:
        with self._lock:
            self.tracks.clear()

    def assign(self, cam_id: int, analyses: list[face.FaceAnalysis], now: Optional[float] = None) -> list[Optional[Track]]:
        """Attach each detected face of one frame to a track (creating tracks as needed). Returns tracks aligned with
        `analyses`; None where nothing was detected."""
        now = self._clock() if now is None else now
        with self._lock:
            live = [t for t in self.tracks.get(cam_id, []) if now - t.last < self._gap()]
            out: list[Optional[Track]] = [None] * len(analyses)
            pairs = sorted(((f, i, j) for i, a in enumerate(analyses) for j, t in enumerate(live)
                            if (f := _fit(t, a)) is not None), reverse=True)
            used_a, used_t = set(), set()
            for _, i, j in pairs:  # greedy: best fits first, one face per track per frame
                if i in used_a or j in used_t:
                    continue
                used_a.add(i)
                used_t.add(j)
                out[i] = live[j]
            for i, a in enumerate(analyses):
                if a.box is None:
                    continue
                t = out[i]
                if t is None:
                    t = Track(id=next(self.ids), cam=cam_id, box=a.box, last=now, first=now)
                    live.append(t)
                    out[i] = t
                t.box, t.last, t.seen = a.box, now, t.seen + 1
                if a.ok and a.feature is not None:
                    t.vec, t.usable = a.feature, t.usable + 1
            self.tracks[cam_id] = sorted(live, key=lambda t: t.last)[-MAX_TRACKS_PER_CAMERA:]
            return out

    def vote(self, t: Track, student_id: Optional[int], score: float) -> int:
        """Record one usable frame's match result. Returns the number of agreeing frames for `student_id` (0 for no match)."""
        with self._lock:
            if student_id is None:
                return 0  # no evidence for anyone; the count for the current candidate is kept
            if t.candidate != student_id:  # a different person in this track: start again, never mix evidence
                t.candidate, t.votes, t.best, t.confirmed = student_id, 0, 0.0, None
            t.votes += 1
            t.best = max(t.best, score)
            return t.votes

    def confirm(self, t: Track, student_id: int) -> None:
        with self._lock:
            t.confirmed = student_id


def status(t: Optional[Track], needed: int) -> str:
    """matched | recognizing | unknown, for the operator display."""
    if t is None:
        return "none"
    if t.confirmed is not None and t.candidate == t.confirmed:
        return "matched"
    if t.candidate is None and t.usable >= needed:
        return "unknown"
    return "recognizing"


# ---- the live-camera tracker: the module-level API used by service.py ----
_live = Tracker(lambda: float(settings.presence_gap_seconds), lambda: _clock())
_tracks = _live.tracks  # the same dict object (tests look inside it); reset() clears it in place


def reset() -> None:
    _live.reset()


def assign(cam_id: int, analyses: list[face.FaceAnalysis], now: Optional[float] = None) -> list[Optional[Track]]:
    return _live.assign(cam_id, analyses, now)


def vote(t: Track, student_id: Optional[int], score: float) -> int:
    return _live.vote(t, student_id, score)


def confirm(t: Track, student_id: int) -> None:
    _live.confirm(t, student_id)
