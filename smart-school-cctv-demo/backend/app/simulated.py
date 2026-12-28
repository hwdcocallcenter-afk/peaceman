"""Synthetic camera footage. These frames are generated, NOT captured; every frame says so."""
import math
import time

import cv2
import numpy as np

W, H = 640, 360


def _background(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    bg = np.zeros((H, W, 3), np.uint8)
    base = rng.integers(60, 110, 3)
    for y in range(H):
        bg[y, :] = np.clip(base + (y / H) * 40, 0, 255)
    vp = (W // 2 + int(rng.integers(-80, 80)), int(H * 0.42))
    for x in range(-W, 2 * W, 60):  # perspective floor lines
        cv2.line(bg, vp, (x, H), (150, 150, 150), 1)
    cv2.rectangle(bg, (0, 0), (W, vp[1]), tuple(int(c * 0.8) for c in base), -1)
    return bg


_BG: dict[int, np.ndarray] = {}


def render(cam_id: int, code: str, name: str, t: float | None = None, offline: bool = False) -> bytes:
    t = time.time() if t is None else t
    if cam_id not in _BG:
        _BG[cam_id] = _background(cam_id)
    img = np.zeros((H, W, 3), np.uint8) if offline else _BG[cam_id].copy()
    if offline:
        cv2.putText(img, "NO SIGNAL", (200, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (90, 90, 90), 3)
    else:
        for i in range(3):  # faceless silhouettes on looping paths
            phase = (t * (0.05 + 0.02 * ((cam_id + i) % 3)) + i / 3 + cam_id * 0.13) % 1.0
            x = int(40 + phase * (W - 80))
            y = int(H * 0.62 + 40 * math.sin(phase * 6.28 + i))
            s = 0.8 + 0.5 * (y - H * 0.5) / H
            col = (40 + 30 * i, 50, 70 + 30 * i)
            cv2.ellipse(img, (x, y), (int(22 * s), int(55 * s)), 0, 0, 360, col, -1)
            cv2.circle(img, (x, int(y - 62 * s)), int(14 * s), (120, 130, 150), -1)
        noise = np.random.default_rng(int(t * 10) % 1000).integers(0, 14, img.shape, dtype=np.uint8)
        img = cv2.add(img, noise)
    cv2.rectangle(img, (0, 0), (W, 26), (0, 0, 160), -1)
    cv2.putText(img, "SIMULATED FEED - NOT REAL CCTV", (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    cv2.putText(img, f"{code} {name}", (8, H - 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    cv2.putText(img, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)), (8, H - 10),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 220, 220), 1)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return buf.tobytes()
