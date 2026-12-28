"""Retry delays that grow, with jitter. A camera that keeps failing is retried less and less often instead of being hammered every few seconds: every
attempt is a connection and a login for the camera, and a recorder locks an account after a handful of refused logins."""
import random
from typing import Callable


class Backoff:
    """delay = base * factor**attempts (capped), spread by +-`jitter` so several cameras that fail together do not retry in step."""

    def __init__(self, factor: float = 2.0, jitter: float = 0.2, rng: Callable[[], float] = random.random):
        self.factor, self.jitter, self.rng, self.n = factor, jitter, rng, 0

    def next(self, base: float, cap: float) -> float:
        d = min(cap, base * (self.factor ** min(self.n, 30)))
        self.n += 1
        return max(0.0, min(cap, d * (1 + self.jitter * (2 * self.rng() - 1))))

    def reset(self) -> None:
        self.n = 0
