"""Measurements for the live camera pipeline: how fast frames arrive, how long reading, building the preview and recognising take, how old a frame is when
it is used, whether the reader falls behind real time, and how much CPU each thread uses. Numbers only: no frames, no faces, nothing identifying.

Everything here is cheap (a few additions per frame) and thread-safe enough for one writer thread and one reading thread under the GIL."""
import time
from collections import deque
from typing import Deque, Optional


def _r(x: float, nd: int = 1) -> float:
    return round(float(x), nd)


class Window:
    """The last `n` values of one measurement, summarised as median / 95th percentile / maximum."""

    def __init__(self, n: int = 200):
        self.v: Deque[float] = deque(maxlen=n)

    def add(self, x: float) -> None:
        self.v.append(float(x))

    def summary(self) -> Optional[dict]:
        vals = sorted(self.v)
        if not vals:
            return None
        n = len(vals)
        return {"n": n, "median": _r(vals[n // 2]), "p95": _r(vals[min(n - 1, int(n * 0.95))]), "max": _r(vals[-1])}


class RateMeter:
    """Events per second over the last `horizon` seconds."""

    def __init__(self, horizon: float = 10.0):
        self.horizon, self.t = horizon, deque()

    def tick(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        self.t.append(now)
        while self.t and now - self.t[0] > self.horizon:
            self.t.popleft()

    def per_second(self) -> float:
        if len(self.t) < 2 or self.t[-1] <= self.t[0]:
            return 0.0
        return _r((len(self.t) - 1) / (self.t[-1] - self.t[0]), 2)


class GapTracker:
    """The time between consecutive frames: how often and how long the picture stalls (over `horizon` seconds)."""

    def __init__(self, horizon: float = 60.0, stall_s: float = 0.5):
        self.horizon, self.stall_s, self.last, self.items = horizon, stall_s, None, deque()

    def reset(self) -> None:
        self.last = None

    def frame(self, now: float) -> None:
        if self.last is not None:
            self.items.append((now, now - self.last))
        self.last = now
        while self.items and now - self.items[0][0] > self.horizon:
            self.items.popleft()

    def summary(self) -> dict:
        gaps = [g for _, g in self.items]
        return {"longest_s": _r(max(gaps), 2) if gaps else 0.0, "stalls": sum(g > self.stall_s for g in gaps), "stall_over_s": self.stall_s, "window_s": self.horizon}


class LagDrift:
    """Wall-clock time elapsed minus stream time elapsed since the connection began (frame timestamps from the decoder). Near zero: frames are used as
    fast as they arrive. Steadily rising: the reader is falling behind real time and frames are piling up, i.e. the picture is getting older."""

    def __init__(self):
        self.w0: Optional[float] = None
        self.p0: Optional[float] = None
        self.value: Optional[float] = None

    def reset(self) -> None:
        self.w0 = self.p0 = self.value = None

    def update(self, wall: float, pts_ms: float) -> None:
        if pts_ms is None or pts_ms <= 0:
            return  # this stream gives no usable timestamps
        if self.w0 is None:
            self.w0, self.p0 = wall, pts_ms
            return
        self.value = (wall - self.w0) - (pts_ms - self.p0) / 1000.0

    def summary(self) -> Optional[float]:
        return None if self.value is None else _r(self.value, 2)


class CpuMeter:
    """CPU use of the CALLING thread over the last `horizon` seconds, as a percentage of one core. Call .sample() from that thread, often enough."""

    def __init__(self, horizon: float = 10.0):
        self.horizon, self.s = horizon, deque()
        self.pct = 0.0

    def sample(self) -> None:
        now = time.perf_counter()
        self.s.append((now, time.thread_time()))
        while len(self.s) > 2 and now - self.s[0][0] > self.horizon:
            self.s.popleft()
        if len(self.s) >= 2 and self.s[-1][0] > self.s[0][0]:
            self.pct = _r((self.s[-1][1] - self.s[0][1]) / (self.s[-1][0] - self.s[0][0]) * 100, 0)


class ProcessCpu:
    """CPU use of the whole server process (all threads), as a percentage of one core, between two calls."""

    def __init__(self):
        self.t, self.c, self.pct = time.perf_counter(), time.process_time(), 0.0

    def sample(self) -> float:
        t, c = time.perf_counter(), time.process_time()
        if t - self.t >= 1.0:
            self.pct = _r((c - self.c) / (t - self.t) * 100, 0)
            self.t, self.c = t, c
        return self.pct
